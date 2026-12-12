#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <fcntl.h>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

constexpr double capital = 1000000.0, allocation = 100000.0, slip = 0.0005;
constexpr int slots = 10;
enum { OPEN, HIGH, LOW, CLOSE, DIVIDEND, PREV_HIGH, PREV_LOW, PREV_CLOSE, EMA9, EMA20, ADV, CLOSE5, CLOSE20 };
enum Event { ENTRY, HARD_STOP, EMA_STOP, TRAIL_STOP, TARGET, TIME_EXIT, REGIME_EXIT, PROFIT_TRIM };
enum Phase { OPENING, INTRADAY, AT_ENTRY };
constexpr int field_count = 13;

struct Prices {
    int days;
    const double* data;
    size_t bytes;
    Prices(const char* path, int symbols, int sessions) : days(sessions) {
        const int file = open(path, O_RDONLY);
        if (file < 0) throw std::runtime_error("Could not open the bar cache");
        bytes = static_cast<size_t>(sessions) * symbols * field_count * sizeof(double);
        struct stat info {};
        if (fstat(file, &info) || static_cast<size_t>(info.st_size) != bytes) {
            close(file);
            throw std::runtime_error("Bar cache size does not match its manifest");
        }
        const auto ptr = mmap(nullptr, bytes, PROT_READ, MAP_PRIVATE, file, 0);
        close(file);
        if (ptr == MAP_FAILED) throw std::runtime_error("Could not map the bar cache");
        data = static_cast<const double*>(ptr);
    }
    ~Prices() { munmap(const_cast<double*>(data), bytes); }
    const double* at(int id, int day) const {
        return data + (static_cast<size_t>(id) * days + day) * field_count;
    }
};

struct Calendar {
    std::vector<int> ordinal, screen;
    Calendar(const char* path, int days) : ordinal(days), screen(days) {
        std::ifstream input(path);
        for (int i = 0; i < days; ++i) input >> ordinal[i] >> screen[i];
        if (!input) throw std::runtime_error("Calendar input is incomplete");
    }
};

struct Rules {
    double risk, gap, pull_depth, ema_buffer, partial, step, trail, arm, breakeven;
    int pull, max_days;
};
std::istream& operator>>(std::istream& in, Rules& r) {
    return in >> r.risk >> r.gap >> r.pull_depth >> r.pull >> r.ema_buffer >> r.partial >>
        r.step >> r.trail >> r.arm >> r.breakeven >> r.max_days;
}

struct ProfitRule {
    int mode;
    double arm, trigger, fraction, keep, rearm;
    int limit, signal;
};


struct Rotation {
    int asset, gate, source;
    double fraction, cap, reserve;
    int top;
};

struct EtfRow {
    double open, close, dividend, ema50_bull, ema100_bull, ema200_bull, momentum;
};

using Etfs = std::vector<std::array<EtfRow, 2>>;

Etfs read_etfs(const char* path, int days) {
    std::ifstream in(path);
    std::string line;
    if (!std::getline(in, line)) throw std::runtime_error("Could not read frozen ETF prices");
    Etfs etfs(days);
    for (auto& row : etfs) {
        if (!std::getline(in, line)) throw std::runtime_error("ETF rows missing");
        std::replace(line.begin(), line.end(), ',', ' ');
        std::istringstream fields(line);
        for (auto& bar : row) {
            if (!(fields >> bar.open >> bar.close >> bar.dividend >> bar.ema50_bull
                         >> bar.ema100_bull >> bar.ema200_bull >> bar.momentum) ||
                !(bar.open > 0 && bar.close > 0 && bar.dividend >= 0))
                throw std::runtime_error("Invalid frozen ETF observation");
        }
    }
    return etfs;
}

struct Trial {
    int id, start, end, max_short, max_long, cooldown;
    double borrow;
    Rules longs, shorts;
    std::string candidates, ledger, allowed_path;
    int exit_disallowed;
    ProfitRule profit;
    std::string checkpoint_days;
    Rotation rotation;
    int entry_policy;
};
std::istream& operator>>(std::istream& in, Trial& trial) {
    return in >> trial.id >> trial.start >> trial.end >> trial.max_short >> trial.max_long >>
        trial.cooldown >> trial.borrow >> trial.longs >> trial.shorts >> trial.candidates >> trial.ledger
        >> trial.allowed_path >> trial.exit_disallowed >> trial.profit.mode >> trial.profit.arm
        >> trial.profit.trigger >> trial.profit.fraction >> trial.profit.keep >> trial.profit.rearm
        >> trial.profit.limit >> trial.profit.signal >> trial.checkpoint_days >> trial.rotation.asset
        >> trial.rotation.gate >> trial.rotation.source >> trial.rotation.fraction >> trial.rotation.cap
        >> trial.rotation.reserve >> trial.rotation.top >> trial.entry_policy;
}

struct Candidate { int id, side; double adv; };
using Candidates = std::vector<std::vector<Candidate>>;
Candidates read_candidates(const std::string& path, int days) {
    Candidates weeks(days);
    std::ifstream file(path, std::ios::binary);
    for (;;) {
        int32_t date, count;
        if (!file.read(reinterpret_cast<char*>(&date), sizeof(date))) break;
        if (!file.read(reinterpret_cast<char*>(&count), sizeof(count)) || date < 0 || date >= days || count < 0)
            throw std::runtime_error("Invalid candidate header");
        auto& group = weeks[date];
        group.reserve(count);
        for (int i = 0; i < count; ++i) {
            int32_t value;
            if (!file.read(reinterpret_cast<char*>(&value), sizeof(value)))
                throw std::runtime_error("Truncated candidate file");
            group.push_back({std::abs(value) - 1, value < 0 ? -1 : 1, 0});
        }
    }
    if (!file.eof()) throw std::runtime_error("Could not read candidate file");
    return weeks;
}

struct Trade {
    int id, side, opened, screened, closed = -1, tier = 1, mark_day;
    double entry, initial, units, mark, best, realized = 0, carry = 0, borrow_cost = 0, dividends = 0;
    int profit_count = 0, profit_epoch = -1;
    double profit_anchor = 0;
    double mtm() const { return side * units * (mark - entry); }
    double pnl() const { return realized + carry + mtm(); }
};

class Portfolio {
    const Trial& settings;
    const Prices& prices;
    const Calendar& calendar;
    const Candidates& candidates;
    const std::vector<uint8_t>& allowed;
    std::vector<int> checkpoints;
    size_t checkpoint_index = 0;
    double cash = capital, peak = capital, min_dd = 0, ending = capital, worst = 0;
    int peak_slots = 0, losses_over_three = 0, gap_stops = 0, ambiguous = 0, stale_days = 0, qualifying = 0;
    int regime_epoch = 0, long_profit_fills = 0;
    double long_profit_proceeds = 0, long_profit_pnl = 0;

    const Etfs& etfs;
    std::array<double, 2> etf_units = {}, etf_dividends = {};
    std::vector<int> ranked_winners;
    double etf_budget = 0, next_budget = 0, etf_bought = 0, etf_sold = 0, etf_etv = 0;
    int etf_buys = 0, etf_sells = 0;
    std::vector<int> open_ids;
    std::vector<int> last_exit;
    std::vector<Trade> trades;
    std::ofstream nav_file, trades_file, fills_file;


    void rank_winners() {
        ranked_winners.clear();
        if (settings.rotation.top <= 0) return;
        for (int ticket : open_ids)
            if (trades[ticket].side == 1) ranked_winners.push_back(ticket);
        std::sort(ranked_winners.begin(), ranked_winners.end(), [&](int a, int b) {
            const auto& left = trades[a];
            const auto& right = trades[b];
            const double gain_a = left.mark / left.entry, gain_b = right.mark / right.entry;
            return gain_a != gain_b ? gain_a > gain_b : left.id < right.id;
        });
        if (ranked_winners.size() > static_cast<size_t>(settings.rotation.top))
            ranked_winners.resize(settings.rotation.top);
    }

    bool can_hold_etf(int day, int index) const {
        const auto& previous = etfs[day];
        switch (settings.rotation.gate) {
            case 1: return allowed[day] == 1;
            case 2: return previous[0].ema200_bull == 1;
            case 3: return previous[index].ema200_bull == 1;
            case 4: return true;
            case 5: return previous[0].ema50_bull == 1;
            case 6: return previous[index].ema50_bull == 1;
            case 7: return previous[index].ema100_bull == 1;
            case 8: return previous[0].ema100_bull == 1;
            default: return true;
        }
    }

    void etf_opening_exits(int day) {
        if (!settings.rotation.asset) return;
        for (int index = 0; index < 2; index++) {
            if (etf_units[index] <= 0) continue;
            const auto& bar = etfs[day][index];
            const double distribution = etf_units[index] * bar.dividend;
            etf_dividends[index] += distribution;
            cash += distribution;
            if (!can_hold_etf(day, index)) {
                const double sale = etf_units[index] * bar.open * (1 - slip);
                etf_sold += sale;
                cash += sale;
                etf_budget += sale;
                etf_units[index] = 0;
                ++etf_sells;
            }
        }
    }

    void etf_opening_entries(int day) {
        const auto& r = settings.rotation;
        if (!r.asset) return;
        etf_budget = std::min(etf_budget, std::max(0., cash));
        if (r.gate == 4 && allowed[day] != 1) return;
        const auto& opening = etfs[day];
        const double etf_open_value = etf_units[0] * opening[0].open + etf_units[1] * opening[1].open;
        const double room = r.cap * ending - etf_open_value;
        const double reserved_cash = std::max(r.reserve, pending.size() * allocation);
        const double available = std::min({etf_budget, cash - reserved_cash, room});
        if (available < 1.) return;
        const auto buy = [&](int index, double dollars) {
            if (dollars < 1. || !can_hold_etf(day, index)) return;
            etf_units[index] += dollars / (opening[index].open * (1 + slip));
            cash -= dollars;
            etf_budget -= dollars;
            etf_bought += dollars;
            ++etf_buys;
        };
        if (r.asset <= 2) buy(r.asset - 1, available);
        else if (r.asset == 3) {
            // A common gate keeps contributions in a 50/50 allocation.
            if (can_hold_etf(day, 0) && can_hold_etf(day, 1)) {
                buy(0, available / 2);
                buy(1, available / 2);
            }
        } else {
            const auto& prior = etfs[day];
            const int top = prior[1].momentum > prior[0].momentum ? 1 : 0;
            buy(can_hold_etf(day, top) ? top : 1 - top, available);
        }
    }

    double etf_pnl() const {
        return etf_sold + etf_dividends[0] + etf_dividends[1] + etf_etv - etf_bought;
    }

    bool can_trade(int day, int side) const {
        return allowed[day] & (side == 1 ? 1 : 2);
    }

    const Rules& rules(int side) const { return side == 1 ? settings.longs : settings.shorts; }

    std::pair<double, Event> stop(const Trade& p, const double* bar) const {
        const auto& r = rules(p.side);
        double trigger = p.entry * (1 - p.side * r.risk);
        Event reason = HARD_STOP;
        const auto improve = [&](double quote, Event type, double& level, Event& event) {
            if (std::isfinite(quote) && p.side * (quote - level) > 0) {
                level = quote;
                event = type;
            }
        };
        if (r.ema_buffer > 0 && std::isfinite(bar[EMA9]) && std::isfinite(bar[EMA20])) {
            const double avg = p.side == 1 ? std::max(bar[EMA9], bar[EMA20]) : std::min(bar[EMA9], bar[EMA20]);
            improve(avg * (1 - p.side * r.ema_buffer), EMA_STOP, trigger, reason);
        }
        const double gain = p.side * (p.best / p.entry - 1);
        if (r.trail > 0 && gain >= r.arm)
            improve(p.best * (1 - p.side * r.trail), TRAIL_STOP, trigger, reason);
        if (r.breakeven > 0 && gain >= r.breakeven)
            improve(p.entry, TRAIL_STOP, trigger, reason);
        return {trigger, reason};
    }

    void fill_record(int ticket, int day, Event event, Phase phase, double reference, double fill, double units, double pnl) {
        if (fills_file.is_open()) {
            const auto& trade = trades[ticket];
            fills_file << ticket << ',' << trade.id << ',' << trade.side << ',' << day << ',' << event << ','
                       << phase << ',' << reference << ',' << fill << ',' << units << ',' << pnl << '\n';
        }
    }

    void cover(int ticket, int day, double reference, double units, Event reason, Phase phase) {
        auto& p = trades[ticket];
        const double fill = reference * (1 - p.side * slip);
        const double profit = p.side * units * (fill - p.entry);
        cash += units * p.entry + profit;
        p.realized += profit;
        if (p.side == 1 && profit > 0) {
            ++long_profit_fills;
            long_profit_proceeds += units * fill;
            long_profit_pnl += profit;
            const auto& rotate = settings.rotation;
            const bool trim = reason == PROFIT_TRIM || reason == TARGET;
            if (rotate.asset && ((rotate.source % 2 == 0) || trim)) {
                const double available = rotate.source <= 2 ? units * fill : profit;
                next_budget += rotate.fraction * available;
            }
        }
        p.units -= units;
        if (reason == TARGET) ++p.tier;
        fill_record(ticket, day, reason, phase, reference, fill, units, profit);
        if (p.units < p.initial * 1e-10) {
            p.units = 0;
            p.closed = day;
            p.mark = fill;
            p.mark_day = day;
            last_exit[p.id] = day;
            if (p.pnl() < -3000.0 - 1e-8) ++losses_over_three;
            worst = std::min(worst, p.pnl() / allocation);
        }
    }

    double target(const Trade& p) const {
        return p.entry * (1 + p.side * p.tier * rules(p.side).step);
    }

    void targets(int ticket, int day, double quote, bool opening) {
        auto& p = trades[ticket];
        const auto& r = rules(p.side);
        if (r.partial <= 0 || !std::isfinite(quote)) return;
        while (p.units > 0) {
            const double level = target(p);
            if (level <= 0 || p.side * (quote - level) < 0) return;
            cover(ticket, day, opening ? quote : level, std::min(p.units, p.initial * r.partial),
                  TARGET, opening ? OPENING : INTRADAY);
        }
    }


    // Only end-of-day state through yesterday, the opening print, and resting
    // intraday order levels are used. The same-bar hard stop retains priority.
    void take_profit(int ticket, int day, const double* b, bool opening) {
        auto& p = trades[ticket];
        const auto& r = settings.profit;
        if (r.mode == 0 || p.side != 1 || p.units <= 0 || p.profit_count >= r.limit) return;
        const double best_gain = p.best / p.entry - 1;
        const double last_gain = p.mark / p.entry - 1;
        const double average = b[r.signal == 1 ? EMA9 : EMA20];
        const bool fresh_peak = p.profit_count == 0 || p.best > p.profit_anchor * (1 + r.rearm);
        const bool weak_close = std::isfinite(average) && b[PREV_CLOSE] < average;
        double reference = 0, units = p.units * r.fraction, anchor = p.best;

        if (r.mode == 1) {
            // Resting independent target ladder. A fraction of current shares is sold at each level.
            for (; p.profit_count < r.limit && p.units > p.initial * r.keep; ) {
                const double threshold = p.entry * (1 + r.arm + p.profit_count * r.trigger);
                if ((opening ? b[OPEN] : b[HIGH]) < threshold) break;
                const double amount = std::min(p.units - p.initial * r.keep, p.units * r.fraction);
                if (!(amount > p.initial * 1e-10)) break;
                cover(ticket, day, opening ? b[OPEN] : threshold, amount, PROFIT_TRIM,
                      opening ? OPENING : INTRADAY);
                ++p.profit_count;
            }
            return;
        }
        if (r.mode == 2 || r.mode == 8) {
            if (best_gain < r.arm || !fresh_peak) return;
            const double threshold = r.mode == 2 ? p.best * (1 - r.trigger)
                : p.entry * (1 + best_gain * r.trigger);
            if ((opening ? b[OPEN] : b[LOW]) <= threshold)
                reference = opening ? b[OPEN] : threshold;
        } else if (r.mode == 3 && opening) {
            // One trim per position per confirmed bear regime, conditional on prior marked gain.
            if (allowed[day] != 2 || p.profit_epoch == regime_epoch || last_gain < r.arm) return;
            if (r.signal && !weak_close) return;
            if (r.trigger > 0 && p.mark > p.best * (1 - r.trigger)) return;
            reference = b[OPEN];
        } else if (r.mode == 4 && opening) {
            if (settings.rotation.top &&
                std::find(ranked_winners.begin(), ranked_winners.end(), ticket) == ranked_winners.end()) return;
            // Rebalance an oversized winner using the preceding close and preceding account equity.
            if (last_gain < r.arm || !(p.units * p.mark > ending * r.trigger)) return;
            if (r.signal && !weak_close) return;
            reference = b[OPEN];
            units = std::min(units, p.units - ending * r.keep / p.mark);
        } else if (r.mode == 5 && opening) {
            if (best_gain < r.arm || !fresh_peak || !std::isfinite(average)
                || !(b[PREV_CLOSE] < average * (1 - r.trigger))) return;
            reference = b[OPEN];
        } else if (r.mode == 6 && opening) {
            // Take money out of profitable positions once per previous account high.
            if (last_gain < r.arm || 1 - ending / peak < r.trigger
                || (p.profit_count > 0 && peak <= p.profit_anchor * (1 + r.rearm))) return;
            if (r.signal && !weak_close) return;
            reference = b[OPEN];
            anchor = peak;
        } else if (r.mode == 7) {
            // Sell strength well above the previously known EMA, maintaining an optional runner.
            if (!std::isfinite(average)) return;
            const double threshold = std::max({p.entry * (1 + r.arm), average * (1 + r.trigger),
                                               p.profit_anchor * (1 + r.rearm)});
            if ((opening ? b[OPEN] : b[HIGH]) >= threshold)
                reference = opening ? b[OPEN] : threshold;
            anchor = reference;
        } else if (r.mode == 9 && opening) {
            // Scale out of profitable trades after a minimum number of sessions.
            if (last_gain < r.arm || day - p.opened < r.trigger || !fresh_peak) return;
            if (r.signal && !weak_close) return;
            reference = b[OPEN];
        }
        if (r.mode != 4) units = std::min(units, p.units - p.initial * r.keep);
        if (!(reference * (1 - slip) > p.entry) || !(units > p.initial * 1e-10)) return;
        cover(ticket, day, reference, units, PROFIT_TRIM, opening ? OPENING : INTRADAY);
        ++p.profit_count;
        p.profit_epoch = regime_epoch;
        p.profit_anchor = anchor;
    }
    void opening_exits(int day) {
        for (const int ticket : open_ids) {
            auto& p = trades[ticket];
            const double* bar = prices.at(p.id, day);
            if (p.side == -1) {
                const double cost = p.units * p.mark * settings.borrow *
                    (calendar.ordinal[day] - calendar.ordinal[day - 1]) / 365.0;
                cash -= cost;
                p.carry -= cost;
                p.borrow_cost += cost;
            }
            if (std::isfinite(bar[DIVIDEND]) && bar[DIVIDEND] > 0) {
                const double credit = p.side * p.units * bar[DIVIDEND];
                p.dividends += credit;
                p.carry += credit;
                cash += credit;
            }
            if (!std::isfinite(bar[OPEN])) continue;
            const auto [level, reason] = stop(p, bar);
            if (p.side * (bar[OPEN] - level) <= 0) {
                if (p.side * (bar[OPEN] - level) < -1e-10) ++gap_stops;
                cover(ticket, day, bar[OPEN], p.units, reason, OPENING);
                continue;
            }
            if (settings.profit.mode) take_profit(ticket, day, bar, true);
            targets(ticket, day, bar[OPEN], true);
            if (p.units > 0 && settings.exit_disallowed && !can_trade(day, p.side)) {
                cover(ticket, day, bar[OPEN], p.units, REGIME_EXIT, OPENING);
                continue;
            }
            if (p.units > 0 && rules(p.side).max_days > 0 && day - p.opened >= rules(p.side).max_days)
                cover(ticket, day, bar[OPEN], p.units, TIME_EXIT, OPENING);
        }
        remove_closed();
    }

    void remove_closed() {
        open_ids.erase(std::remove_if(open_ids.begin(), open_ids.end(),
                       [&](int id) {return trades[id].closed >= 0;}), open_ids.end());
    }

    bool passes(const Candidate& c, const double* b) const {
        const auto& r = rules(c.side);
        const double previous_edge = b[c.side == 1 ? PREV_HIGH : PREV_LOW];
        if (!std::isfinite(b[OPEN]) ||
            (settings.entry_policy == 0 && (!std::isfinite(b[HIGH]) || !std::isfinite(b[LOW]))) ||
            !std::isfinite(b[ADV]) || !std::isfinite(previous_edge) ||
            c.side * (b[OPEN] - previous_edge * (1 + c.side * r.gap)) < 0)
            return false;
        if (!r.pull) return true;
        const double factor = 1 - c.side * r.pull_depth;
        const bool hit9 = c.side * (b[PREV_CLOSE] - b[EMA9] * factor) < 0;
        const bool hit20 = c.side * (b[PREV_CLOSE] - b[EMA20] * factor) < 0;
        if (r.pull == 3) return hit9;
        if (r.pull == 4) return hit20;
        return r.pull == 2 ? hit9 && hit20 : hit9 || hit20;
    }

    std::vector<Candidate> pending;
    int pending_week = -1;

    bool enter(int day, int week, const Candidate& candidate) {
        const double reference = prices.at(candidate.id, day)[OPEN];
        const double fill = reference * (1 + candidate.side * slip);
        if (!(fill > 0) || !std::isfinite(fill)) return false;
        const double units = allocation / fill;
        const int ticket = static_cast<int>(trades.size());
        trades.push_back({candidate.id, candidate.side, day, week, -1, 1, day, fill, units, units, reference, reference});
        open_ids.push_back(ticket);
        cash -= allocation;
        fill_record(ticket, day, ENTRY, OPENING, reference, fill, units, 0);
        return true;
    }

    void opening_entries(int day, int week) {
        if (week < 0 || open_ids.size() >= slots || cash < allocation - 1e-7) return;
        int short_count = 0, long_count = 0;
        for (const int ticket : open_ids) {
            if (trades[ticket].side == 1) ++long_count;
            else ++short_count;
        }
        std::vector<Candidate> ready;
        for (auto c : candidates[week]) {
            if (!can_trade(day, c.side)) continue;
            if ((c.side == 1 && long_count >= settings.max_long) ||
                (c.side == -1 && short_count >= settings.max_short) ||
                day - last_exit[c.id] <= settings.cooldown) continue;
            const double* b = prices.at(c.id, day);
            if (!passes(c, b)) continue;
            if (std::any_of(open_ids.begin(), open_ids.end(), [&](int ticket){return trades[ticket].id == c.id;}))
                continue;
            c.adv = b[ADV];
            ready.push_back(c);
        }
        qualifying += static_cast<int>(ready.size());
        std::sort(ready.begin(), ready.end(), [](const Candidate& a, const Candidate& b) {
            if (a.adv != b.adv) return a.adv > b.adv;
            return a.id < b.id;
        });
        int reserved = 0;
        for (const auto& c : ready) {
            if (open_ids.size() + reserved >= slots || cash < (reserved + 1) * allocation - 1e-7) break;
            if ((c.side == 1 && long_count >= settings.max_long) ||
                (c.side == -1 && short_count >= settings.max_short)) continue;
            if (settings.entry_policy == 1) {
                if (std::any_of(pending.begin(), pending.end(), [&](const Candidate& p){return p.id == c.id;}))
                    continue;
                pending.push_back(c);
                pending_week = week;
                ++reserved;
            } else if (!enter(day, week, c)) {
                continue;
            }
            if (c.side == 1) ++long_count;
            else ++short_count;
        }
        peak_slots = std::max(peak_slots, static_cast<int>(open_ids.size()));
    }

    void intraday(int day) {
        for (const int ticket : open_ids) {
            auto& p = trades[ticket];
            const double* b = prices.at(p.id, day);
            const auto [level, reason] = stop(p, b);
            if (p.opened == day && p.side * (b[OPEN] - level) <= 0) {
                cover(ticket, day, b[OPEN], p.units, reason, AT_ENTRY);
                continue;
            }
            const double favorable = b[p.side == 1 ? HIGH : LOW];
            const double adverse = b[p.side == 1 ? LOW : HIGH];
            if (p.side * (adverse - level) <= 0) {
                if (rules(p.side).partial > 0 && target(p) > 0 && p.side * (favorable - target(p)) >= 0) ++ambiguous;
                cover(ticket, day, level, p.units, reason, INTRADAY);
                continue;
            }
            if (settings.profit.mode) take_profit(ticket, day, b, false);
            targets(ticket, day, favorable, false);
            if (p.units > 0 && std::isfinite(b[CLOSE])) {
                p.mark = b[CLOSE];
                p.mark_day = day;
                if (p.side * (b[CLOSE] - p.best) > 0) p.best = b[CLOSE];
            } else if (p.units > 0) {
                ++stale_days;
            }
        }
        remove_closed();
    }

    void mark(int day) {
        double long_value = 0, short_value = 0;
        for (const int ticket : open_ids) {
            const auto& p = trades[ticket];
            if (p.side == 1) long_value += p.entry * p.units + p.mtm();
            else short_value += p.entry * p.units + p.mtm();
        }
        etf_etv = etf_units[0] * etfs[day][0].close + etf_units[1] * etfs[day][1].close;
        ending = cash + long_value + short_value + etf_etv;
        peak = std::max(peak, ending);
        min_dd = std::min(min_dd, ending / peak - 1);
        if (checkpoint_index < checkpoints.size() && checkpoints[checkpoint_index] == day) {
            std::cout << settings.id << ',' << day << ',' << ending << ',' << min_dd << ','
                      << trades.size() << ',' << open_ids.size() << ',' << long_profit_fills << ','
                      << long_profit_pnl << ',' << long_profit_proceeds << ',' << stale_days << ',' << etf_buys << ',' << etf_sells << ',' << etf_bought << ',' << etf_sold << ',' << etf_etv << ',' << etf_pnl() << ',' << cash << '\n';
            ++checkpoint_index;
        }
        if (nav_file.is_open()) nav_file << day << ',' << ending << ',' << cash << ',' << long_value << ','
                                       << short_value << ',' << open_ids.size() << ',' << ending / peak - 1 << ',' << int(allowed[day]) << '\n';
    }

public:
    Portfolio(const Trial& trial, const Prices& prices, const Calendar& calendar,
              int symbols, const Candidates& candidates, const std::vector<uint8_t>& permissions, const Etfs& etfs)
        : settings(trial), prices(prices), calendar(calendar),
          candidates(candidates), allowed(permissions), etfs(etfs), last_exit(symbols, -1000000) {
        std::istringstream dates(trial.checkpoint_days == "-" ? "" : trial.checkpoint_days);
        std::string day;
        for (int previous = trial.start; std::getline(dates, day, ','); ) {
            const int parsed = std::stoi(day);
            if (parsed <= previous || parsed > trial.end)
                throw std::runtime_error("Invalid checkpoint sequence");
            checkpoints.push_back(parsed);
            previous = parsed;
        }
        if (!checkpoints.empty() && checkpoints.back() != trial.end)
            throw std::runtime_error("Checkpoints must include the final replay day");
        if (trial.ledger != "-") {
            nav_file.open(trial.ledger + "-nav.csv");
            trades_file.open(trial.ledger + "-trades.csv");
            fills_file.open(trial.ledger + "-fills.csv");
            if (!nav_file || !trades_file || !fills_file) throw std::runtime_error("Could not write ledgers");
            nav_file << std::setprecision(15) << "day,nav,cash,long_equity,short_equity,positions,drawdown,permitted_sides\n";
            fills_file << std::setprecision(15) << "ticket,sid,side,day,event,phase,reference,fill,units,realized_pnl\n";
        }
    }

    void run() {
        if (settings.longs.risk <= 0 || settings.longs.risk >= .03 ||
            settings.shorts.risk <= 0 || settings.shorts.risk >= .03)
            throw std::runtime_error("Initial stop outside requested range");
        mark(settings.start);
        int week = settings.start;
        while (week >= 0 && !calendar.screen[week]) --week;
        for (int day = settings.start + 1; day <= settings.end; ++day) {
            if (allowed[day] != allowed[day - 1]) ++regime_epoch;
            rank_winners();
            etf_opening_exits(day);
            opening_exits(day);
            for (const auto& candidate : pending) {
                // The previous session reserved these orders. A missing opening
                // print expires that order without substituting another name.
                if (cash >= allocation - 1e-7) enter(day, pending_week, candidate);
            }
            pending.clear();
            opening_entries(day, week);
            // ETF buys are funded by earlier stock sells and follow stock entry orders.
            etf_opening_entries(day);
            intraday(day);
            etf_budget = std::min(etf_budget + next_budget, std::max(0., cash));
            next_budget = 0;
            mark(day);
            if (calendar.screen[day]) week = day;
        }
        if (checkpoint_index != checkpoints.size())
            throw std::runtime_error("Replay skipped one or more checkpoints");
        report();
    }

    void report() {
        int longs = 0, shorts = 0, wins = 0, closed = 0, short_wins = 0, short_closed = 0, marked_wins = 0;
        double long_pnl = 0, short_pnl = 0, borrowed = 0, final_stale_value = 0, avg_win = 0, avg_loss = 0;
        int closed_losses = 0;
        if (trades_file.is_open())
            trades_file << std::setprecision(15) << "ticket,sid,side,opened,screened,closed,entry,initial,remaining,mark,"
                "mark_day,trade_pnl,fill_pnl,borrow,dividends,target_fills\n";
        for (size_t ticket = 0; ticket < trades.size(); ++ticket) {
            const auto& p = trades[ticket];
            const double gain = p.pnl();
            marked_wins += gain > 0;
            if (p.side == 1) {
                ++longs;
                long_pnl += gain;
            } else {
                ++shorts;
                short_pnl += gain;
                borrowed += p.borrow_cost;
            }
            if (p.closed >= 0) {
                ++closed;
                wins += gain > 0;
                if (gain > 0) avg_win += gain;
                if (gain < 0) { avg_loss += gain; ++closed_losses; }
                if (p.side == -1) { ++short_closed; short_wins += gain > 0; }
            } else if (p.mark_day != settings.end) {
                final_stale_value += p.entry * p.units + p.mtm();
            }
            if (trades_file.is_open())
                trades_file << ticket << ',' << p.id << ',' << p.side << ',' << p.opened << ',' << p.screened << ','
                    << p.closed << ',' << p.entry << ',' << p.initial << ',' << p.units << ',' << p.mark << ',' << p.mark_day
                    << ',' << gain << ',' << p.realized << ',' << p.borrow_cost << ',' << p.dividends << ',' << p.tier - 1 << '\n';
        }
        if (std::abs(capital + long_pnl + short_pnl + etf_pnl() - ending) > .01)
            throw std::runtime_error("Trade P&L does not reconcile to portfolio equity");
        if (!checkpoints.empty()) return;
        std::cout << settings.id << ',' << ending << ',' << min_dd << ',' << longs << ',' << shorts << ',' << closed
            << ',' << wins << ',' << short_closed << ',' << short_wins << ',' << long_pnl << ',' << short_pnl
            << ',' << borrowed << ',' << worst << ',' << losses_over_three << ',' << gap_stops << ',' << ambiguous
            << ',' << peak_slots << ',' << stale_days << ',' << final_stale_value << ',' << qualifying
            << ',' << (wins ? avg_win / wins : 0) << ',' << (closed_losses ? avg_loss / closed_losses : 0)
            << ',' << marked_wins << ',' << long_profit_fills << ',' << long_profit_proceeds
            << ',' << long_profit_pnl << '\n';
    }
};

int main(int argc, char** argv) {
    try {
        if (argc != 6) throw std::runtime_error("Use replay bars symbols sessions calendar ETF-file");
        const int symbols = std::stoi(argv[2]), days = std::stoi(argv[3]);
        const Prices prices(argv[1], symbols, days);
        const Calendar calendar(argv[4], days);
        const auto etfs = std::string(argv[5]) == "-" ? Etfs(days) : read_etfs(argv[5], days);
        std::cout << std::setprecision(16);

        Trial trial {};
        std::string candidate_path, permission_path;
        Candidates candidates;
        std::vector<uint8_t> permissions(days);
        std::string line;
        while (std::getline(std::cin, line)) {
            std::istringstream request(line);
            std::string version;
            if (!(request >> version) || version != "spy-v1" || !(request >> trial) ||
                (request >> version))
                throw std::runtime_error("Malformed spy-v1 trial");
            if (trial.start < 0 || trial.end <= trial.start || trial.end >= days ||
                trial.entry_policy < 0 || trial.entry_policy > 1 ||
                (trial.rotation.asset && std::string(argv[5]) == "-"))
                throw std::runtime_error("Invalid trial policy, window or ETF input");
            if (candidate_path.empty()) {
                candidate_path = trial.candidates;
                permission_path = trial.allowed_path;
                candidates = read_candidates(candidate_path, days);
                std::ifstream input(permission_path, std::ios::binary);
                if (!input.read(reinterpret_cast<char*>(permissions.data()), days) ||
                    input.peek() != std::char_traits<char>::eof() ||
                    std::any_of(permissions.begin(), permissions.end(), [](uint8_t x){return x > 3;}))
                    throw std::runtime_error("Invalid frozen daily regime mask");
            } else if (candidate_path != trial.candidates || permission_path != trial.allowed_path) {
                throw std::runtime_error("One command batch must share frozen candidate and gate files");
            }
            Portfolio(trial, prices, calendar, symbols, candidates, permissions, etfs).run();
        }
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
