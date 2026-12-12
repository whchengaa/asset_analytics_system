// Daily cash-equity replay. Signals and protective levels use completed bars.
#include <algorithm>
#include <cmath>
#include <limits>
#include <vector>

struct Settings {
    int slots, cadence, regime, shutdown, technical, cooldown, probation, rank_skip, breadth;
    double gross, halt, trim_gain, trim, second_gain, second_trim, arm, trail, breakeven,
           full_target, time_gain, max_gap, cost, max_adv, reduce, volatility;
};
struct Stats {
    double nav, drawdown, mean_weight, gain, loss, mean_win_r, mean_loss_r, worst_r, turnover;
    int trades, wins, stops, gaps, stale, trimmed, halted, open, names;
};
struct Position {
    int s, date;
    double entry, qty, basis, proceeds, peak, stop, mark;
    bool first=false, second=false, breach=false;
};
constexpr int fields=13;
constexpr int bfields=8;
constexpr double start_cash=1000000.0;

extern "C" Stats replay(const float* quotes,const int* signals,const double* market,int count,int top,
                       int start,int end,const Settings* p,double* curve,double* ledger,int limit,const int* removed) {
    const Settings& set=*p;
    Stats out{};
    double cash=start_cash, nav=cash, peak=nav, held_sum=0, sum_win=0, sum_loss=0;
    bool park=false, kill=false;
    int slots=set.slots;
    std::vector<Position> positions;
    positions.reserve(slots);
    std::vector<int> last_exit(count,-100000), touched(count,0);
    auto bar=[&](int d,int s){return quotes+(static_cast<long long>(d)*count+s)*fields;};
    auto sell=[&](Position& pos,double px,double qty){
        double receipt=px*qty*(1-set.cost);
        cash+=receipt;
        pos.proceeds+=receipt;
        pos.qty-=qty;
        out.turnover+=receipt;
    };
    auto finish=[&](Position& pos,int d,double px,int reason) {
        sell(pos,px,pos.qty);
        double pnl=pos.proceeds-pos.basis;
        double r=10*pnl/pos.basis;
        if(pnl>0){out.gain+=pnl;out.wins++;sum_win+=r;}
        else{out.loss-=pnl;sum_loss+=r;}
        out.worst_r=std::min(out.worst_r,r);
        if(ledger && out.trades<limit){
            double* t=ledger+11*out.trades;
            t[0]=pos.s;t[1]=pos.date;t[2]=d;t[3]=pos.entry;t[4]=px;t[5]=pos.basis;
            t[6]=pos.proceeds;t[7]=r;t[8]=reason;t[9]=pos.first;t[10]=pos.second;
        }
        out.trades++;
        last_exit[pos.s]=d;
    };
    for(int d=start;d<=end;++d) {
        const double* m=market+(d-1)*bfields;
        bool open_gate=true;
        if(set.regime>0)open_gate=m[1]>m[set.regime];
        if(set.breadth>0)open_gate=open_gate && m[7]>=set.breadth*.01;
        size_t j=0;
        while(j<positions.size()){
            auto& pos=positions[j];
            double op=bar(d,pos.s)[0];
            int code=0;
            if(std::isfinite(op)){
                if(op<=pos.stop){code=1;out.stops++;out.gaps++;}
                else if(kill)code=8;
                else if(set.shutdown && !open_gate)code=7;
                else if(pos.breach)code=3;
                else if(d-pos.date>1007)code=5;
                else if(set.probation && d-pos.date>=set.probation && pos.peak<pos.entry*(1+set.time_gain))code=4;
                else if(set.full_target>0 && op>=pos.entry*(1+set.full_target))code=2;
            }
            if(code){finish(pos,d,op,code);positions.erase(positions.begin()+j);}
            else {
                if(std::isfinite(op) && pos.first==false && set.trim>0 && op>=pos.entry*(1+set.trim_gain)){
                    pos.first=true;out.trimmed++;sell(pos,op,pos.qty*set.trim);
                }
                if(std::isfinite(op) && pos.first && !pos.second && set.second_trim>0 && op>=pos.entry*(1+set.second_gain)){
                    pos.second=true;sell(pos,op,pos.qty*set.second_trim);
                }
                ++j;
            }
        }
        double live=0;
        for(auto& pos:positions)live+=pos.qty*pos.mark;
        double open_nav=cash+live;
        double gross=set.gross;
        double dd=1-nav/peak;
        if(set.reduce>0)gross*=std::max(.20,1-dd/set.reduce);
        double allocation=open_nav*gross/slots;
        if(d<end && !park && !kill && open_gate && (set.cadence==1 || d%set.cadence==0)){
            const int* candidates=signals+(d-1)*top;
            for(int k=set.rank_skip;k<top && static_cast<int>(positions.size())<slots && cash>0.00001;++k){
                int s=candidates[k];
                if(s<0)break;
                if((removed && removed[s]) || d-last_exit[s]<=set.cooldown)continue;
                bool exists=false;
                for(auto& pos:positions)if(pos.s==s){exists=true;break;}
                if(exists)continue;
                const float* before=bar(d-1,s);
                const float* today=bar(d,s);
                double op=today[0], last=before[3];
                if(!(op>0 && last>0 && op>=last*.95 && op<=last*(1+set.max_gap)))continue;
                double risk_allocation=allocation;
                if(set.volatility>0 && before[12]>.016)risk_allocation*=std::clamp(set.volatility/before[12],.25,1.0);
                double stake=std::min({risk_allocation,cash,std::max(0.0,open_nav*gross-live),
                                      set.max_adv*before[9]});
                if(stake<0.005*open_nav)continue;
                double fill=op*(1+set.cost);
                cash-=stake;
                live+=stake;
                positions.push_back({s,d,fill,stake/fill,stake,0,op,.90*fill,op});
                out.turnover+=stake;
                touched[s]=1;
            }
        }
        live=0;
        j=0;
        while(j<positions.size()){
            auto& pos=positions[j];
            const float* row=bar(d,pos.s);
            bool tradable=std::isfinite(row[3]) && std::isfinite(row[0]) && std::isfinite(row[1]) && std::isfinite(row[2]);
            if(!tradable){
                out.stale++;
                if(d==end){finish(pos,d,pos.mark,9);positions.erase(positions.begin()+j);continue;}
                live+=pos.mark*pos.qty;
                ++j;continue;
            }
            if(row[2]<=pos.stop){
                double px=std::min(static_cast<double>(row[0]),pos.stop);
                if(px<pos.stop)out.gaps++;
                out.stops++;finish(pos,d,px,1);positions.erase(positions.begin()+j);continue;
            }
            if(set.full_target>0 && row[1]>=pos.entry*(1+set.full_target)){
                finish(pos,d,pos.entry*(1+set.full_target),2);positions.erase(positions.begin()+j);continue;
            }
            if(!pos.first && set.trim>0 && row[1]>=pos.entry*(1+set.trim_gain)){
                pos.first=true;out.trimmed++;
                sell(pos,pos.entry*(1+set.trim_gain),pos.qty*set.trim);
            }
            if(pos.first && !pos.second && set.second_trim>0 && row[1]>=pos.entry*(1+set.second_gain)){
                pos.second=true;
                sell(pos,pos.entry*(1+set.second_gain),pos.qty*set.second_trim);
            }
            if(d==end){
                out.open++;
                finish(pos,d,row[3],6);positions.erase(positions.begin()+j);continue;
            }
            pos.mark=row[3];
            pos.peak=std::max(pos.peak,pos.mark);
            if(set.breakeven>=0 && pos.peak>=pos.entry*(1+set.breakeven))pos.stop=std::max(pos.stop,pos.entry);
            if(pos.peak>=pos.entry*(1+set.arm)){
                if(set.trail>0)pos.stop=std::max(pos.stop,pos.peak*(1-set.trail));
                if(set.technical && row[set.technical]>0 && pos.mark<row[set.technical])pos.breach=true;
            }
            live+=pos.qty*pos.mark;
            ++j;
        }
        nav=cash+live;
        peak=std::max(peak,nav);
        out.drawdown=std::max(out.drawdown,1-nav/peak);
        if(set.halt>0 && !park && 1-nav/peak>=set.halt){kill=true;park=true;out.halted=d+1;}
        held_sum+=(nav>0?live/nav:0);
        if(curve){curve[4*d]=nav;curve[4*d+1]=cash;curve[4*d+2]=1-nav/peak;curve[4*d+3]=positions.size();}
    }
    out.nav=nav;
    out.mean_weight=held_sum/(end-start+1);
    out.mean_win_r=out.wins?sum_win/out.wins:0;
    out.mean_loss_r=out.trades>out.wins?sum_loss/(out.trades-out.wins):0;
    for(int flag:touched)out.names+=flag;
    return out;
}
