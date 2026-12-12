#include <algorithm>
#include <cmath>
#include <fstream>
#include <vector>

struct Position {
    int symbol, enter;
    double quantity, entry, stop, peak, mark, cost, partial_proceeds = 0.;
    bool scaled = false;
};

extern "C" void momentum(
    const float* open, const float* low, const float* high, const float* close,
    const int* picks, const int n, const int k, const int start, const int end,
    const int slots, const int cooldown, const double budget, const double arm,
    const double trail, const double target, const double fraction,
    const double cost, const double exposure, const int entry_cutoff_sessions, const bool liquidate_at_end,
    double* stats, const char* ledger
) {
    std::vector<Position> positions;
    std::vector<int> eligible(n, start);
    double cash=1.0, peak=1.0, drawdown=0., pnl_win=0., pnl_loss=0., best=0.;
    int n_exits=0, wins=0, entries=0, ten=0, gap=0;
    int exposed=0;
    std::ofstream log;
    if (ledger && ledger[0]) {
        log.open(ledger);
        log << "symbol_id,buy_day,exit_day,buy,final_sell,total_return,peak_gain,reason\n";
        log.precision(12);
    }
    auto finalize = [&](const Position& p, double price, int day, const char* reason) {
        cash += p.quantity*price*(1.-cost);
        const double multiple=(p.partial_proceeds+p.quantity*price*(1.-cost))/p.cost;
        const double result=multiple-1.;
        if (result>0.) {pnl_win+=result; ++wins;}
        else pnl_loss-=result;
        ++n_exits;
        if (p.peak>=10.*p.entry) ++ten;
        best=std::max(best,result);
        eligible[p.symbol]=day+cooldown+1;
        if (log.is_open()) log << p.symbol << ',' << p.enter << ',' << day << ',' << p.entry << ','
                              << price << ',' << result << ',' << p.peak/p.entry-1. << ',' << reason << '\n';
    };
    for (int day=start; day<=end; ++day) {
        const int row=day*n;
        double open_value=cash;
        // Opening-gap exits. A stop is an order known at the prior close.
        for (int pi=static_cast<int>(positions.size())-1; pi>=0; --pi) {
            const auto& held=positions[pi];
            const double op=open[row+held.symbol];
            if (op>0. && op<=held.stop) {
                if (op<held.stop) ++gap;
                finalize(held,op,day,"open stop");
                positions.erase(positions.begin()+pi);
            }
        }
        open_value=cash;
        double invested=0.;
        for (const auto& held:positions) {
            const double op=open[row+held.symbol];
            invested += held.quantity*(op>0. ? op : held.mark);
        }
        open_value+=invested;
        if ((entry_cutoff_sessions < 0 || end-day >= entry_cutoff_sessions) && day>0 && picks[(day-1)*k]>=0) {
            for (int j=0; j<k && static_cast<int>(positions.size())<slots; ++j) {
                const int symbol=picks[(day-1)*k+j];
                if (symbol<0) break;
                const double op=open[row+symbol], prev=close[row+symbol-n];
                if (day<eligible[symbol] || !(op>0. && prev>0.) || op/prev>1.12 || op/prev<.85) continue;
                if (std::any_of(positions.begin(),positions.end(),[&](const auto& p){return p.symbol==symbol;})) continue;
                const double deployed=std::min({cash, open_value*budget/slots,
                                                std::max(0.,open_value*exposure-invested)});
                if (deployed<open_value*.01) break;
                const double qty=deployed/(op*(1.+cost));
                cash-=deployed;
                invested+=qty*op;
                positions.push_back({symbol,day,qty,op,.9*op,op,op,deployed});
                ++entries;
            }
        }
        bool active=!positions.empty();
        for (int pi=static_cast<int>(positions.size())-1; pi>=0; --pi) {
            auto& held=positions[pi];
            const int ix=row+held.symbol;
            const double lo=low[ix], hi=high[ix], px=close[ix];
            if (lo>0. && lo<=held.stop) {
                finalize(held,held.stop,day,"stop");
                positions.erase(positions.begin()+pi);
                continue;
            }
            // Stop gets priority when both stop and target appear in one daily range.
            if (!held.scaled && fraction>0. && hi>=held.entry*target) {
                const double sale=held.quantity*fraction;
                const double received=sale*held.entry*target*(1.-cost);
                cash+=received;
                held.partial_proceeds+=received;
                held.quantity-=sale;
                held.scaled=true;
                if (fraction>=1.) {
                    finalize(held,held.entry*target,day,"target");
                    positions.erase(positions.begin()+pi);
                    continue;
                }
            }
            if (px>0.) {
                held.mark=px;
                held.peak=std::max(held.peak,px);
            }
            if (day==end && liquidate_at_end && px>0.) {
                finalize(held,px,day,"end");
                positions.erase(positions.begin()+pi);
                continue;
            }
            // Magnitude and direction flow from the final close into next session's stop.
            if (held.peak>=held.entry*arm) held.stop=std::max({held.stop,held.entry,held.peak*(1.-trail)});
        }
        double equity=cash;
        for (const auto& p:positions) equity+=p.quantity*p.mark;
        peak=std::max(peak,equity);
        drawdown=std::max(drawdown,1.-equity/peak);
        exposed+=active;
    }
    double final_nav = cash;
    for (const auto& held : positions) final_nav += held.quantity * held.mark;
    stats[0]=final_nav-1.;stats[1]=drawdown;stats[2]=entries;stats[3]=wins;
    stats[4]=n_exits;stats[5]=pnl_win;stats[6]=pnl_loss;stats[7]=best;stats[8]=ten;
    stats[9]=gap;stats[10]=exposed;
}
