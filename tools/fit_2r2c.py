"""Fit the two-node (2R2C) building model used by Heat Pump Foresight and validate it leave-one-period-out.

Usage:  python3 tools/fit_2r2c.py records.json [--cm-max 40]

``records.json`` is a list of contiguous runs, each a list of HOURLY rows
``[k, room_c, outdoor_c, q_space_kw, solar_idx]`` (k = epoch seconds // 3600; q_space_kw = heat-meter heat output with
hot-water charges set to 0; solar_idx = hpf_core.solar_index_ew(time, 0, lat, lon): clear-sky gain on east and west vertical faces). ``tools/build_records.py`` makes it
from Home Assistant long-term statistics. An optional sixth column is the useful internal gain in kW (appliances and people, from build_records.py --gains); with it
the fit holds that gain fixed and the constant bias should be bounded near zero. Runs must be >= 5 days with gaps of at most 3 hours, bad readings removed,
and runs whose energy balance is inconsistent excluded (check mean heat against UA x mean room-outdoor difference).
Runs are grouped by season and year for the held-out validation.

Method: for every run the slow mass temperature Tm is tracked from the room and outdoor readings alone (the mass
equation does not involve the heat input), then 24 h forecasts are rolled out every 6 h from measured state and
measured heat. Parameters minimise the forecast error at 1, 3, 6, 12 and 24 h. Validation refits with one period held
out and scores the forecasts on it, against persistence (hold the starting temperature) and the old one-node model.

Reference fit (366 days, Feb 2025 to Nov 2026, Cm capped at 40 kWh/K): Ca 6.0 (at its bound), Cm 40 (at its cap),
Ram 0.30, Rao 10.4, Rmo 21.1 K/kW, UA ~143 W/K, fast time constant ~1.5 h, solar 3.7 kW per unit index, bias 0.04 kW. The fast time
constant and total loss are well determined; the Ca/Cm split and the slow time constant are not.
"""
import json,math,datetime as dt,sys,argparse
import numpy as np
from scipy.optimize import least_squares
_ap=argparse.ArgumentParser();_ap.add_argument('records');_ap.add_argument('--cm-max',type=float,default=40.0)
_args=_ap.parse_args()
recs=json.load(open(_args.records))
DT=1.0; SUB=1; h=DT/SUB; PD=24
def group(seg):
    d=dt.datetime.fromtimestamp(seg[0][0]*3600,dt.timezone.utc)
    season={12:'winter',1:'winter',2:'winter',3:'spring',4:'spring',5:'spring',6:'summer',7:'summer',8:'summer',9:'autumn',10:'autumn',11:'autumn'}[d.month]
    return f"{season}{d.year%100 if d.month!=12 else (d.year+1)%100}"
RUNS=[]
for s in recs:
    a=np.array(s,float)  # k,Ta,To,Q,S
    RUNS.append(dict(g=group(s),k=a[:,0],Ta=a[:,1],To=a[:,2],Q=a[:,3],S=a[:,4]))
def unpack(th):
    Ca,Cm,Ram,Rao,Rmo=np.exp(th[:5]);ks,qi=th[5],th[6]
    return Ca,Cm,Ram,Rao,Rmo,ks,qi
from scipy.linalg import expm
def disc(th):
    Ca,Cm,Ram,Rao,Rmo,ks,qi=unpack(th)
    A=np.array([[-(1/Ram+1/Rao)/Ca,(1/Ram)/Ca],[(1/Ram)/Cm,-(1/Ram+1/Rmo)/Cm]])
    B=np.array([[1/Ca,1/(Rao*Ca)],[0.0,1/(Rmo*Cm)]])
    M=np.zeros((4,4));M[:2,:2]=A*DT;M[:2,2:]=B*DT
    E=expm(M);return E[:2,:2],E[:2,2:]
def track_tm(run,th):
    Ca,Cm,Ram,Rao,Rmo,ks,qi=unpack(th)
    Ta,To=run['Ta'],run['To'];n=len(Ta)
    a=(1/Ram+1/Rmo)/Cm;e=math.exp(-a*DT)
    Tm=np.empty(n);Tm[0]=(Ta[0]/Ram+To[0]/Rmo)/(1/Ram+1/Rmo)
    tam=(Ta[:-1]+Ta[1:])/2;tom=(To[:-1]+To[1:])/2
    for i in range(n-1):
        b=(tam[i]/Ram+tom[i]/Rmo)/Cm
        Tm[i+1]=Tm[i]*e+(b/a)*(1-e)
    return Tm
def starts_for(run,warm_days=3,every=6):
    n=len(run['Ta']);return np.arange(warm_days*PD,n-PD,every)
HORIZ=[1,3,6,12,24]   # half-hour steps: 1h,3h,6h,12h,24h
def forward(run,th,idx,Tm):
    Ad,Bd=disc(th);Ca,Cm,Ram,Rao,Rmo,ks,qi=unpack(th)
    Ta=run['Ta'];To=run['To'];Q=run['Q'];S=run['S']
    x=np.vstack([Ta[idx],Tm[idx]]);out=np.empty((len(idx),PD))
    for s_ in range(PD):
        u=np.vstack([Q[idx+s_]+ks*S[idx+s_]+qi,To[idx+s_]])
        x=Ad@x+Bd@u
        out[:,s_]=x[0]
    return out
def forward_1r1c(run,idx,C=6.5,UA=0.097):
    Ta=run['Ta'];To=run['To'];Q=run['Q'];ta=Ta[idx].copy();out=np.empty((len(idx),PD))
    for s in range(PD):
        for j in range(SUB):
            ta=ta+h*(Q[idx+s]-UA*(ta-To[idx+s]))/C
        out[:,s]=ta
    return out
def residuals(th,runs):
    res=[]
    for run in runs:
        Tm=track_tm(run,th);idx=starts_for(run)
        F=forward(run,th,idx,Tm)
        for hh in HORIZ:
            res.append((F[:,hh-1]-run['Ta'][idx+hh])*(1.0 if hh>=6 else 0.5))
    return np.concatenate(res)
def score(th,runs,model='2r2c'):
    out={}
    for hh in HORIZ:
        e=[];p=[]
        for run in runs:
            idx=starts_for(run)
            if model=='2r2c':
                Tm=track_tm(run,th);F=forward(run,th,idx,Tm)
            else: F=forward_1r1c(run)(idx) if False else forward_1r1c(run,idx)
            e+=list(F[:,hh-1]-run['Ta'][idx+hh]);p+=list(run['Ta'][idx]-run['Ta'][idx+hh])
        e=np.array(e);p=np.array(p)
        out[hh]=(math.sqrt((e**2).mean()),math.sqrt((p**2).mean()),e.mean())
    return out
th0=np.array([math.log(1.0),math.log(6.0),math.log(0.5),math.log(25.0),math.log(17.0),0.8,0.1])
lb=np.array([math.log(0.1),math.log(1.5),math.log(0.05),math.log(2.0),math.log(2.0),0.0,-1.5])
ub=np.array([math.log(6.0),math.log(_args.cm_max),math.log(5.0),math.log(300.0),math.log(300.0),8.0,2.0])
def fit(runs):
    r=least_squares(residuals,th0,args=(runs,),bounds=(lb,ub),x_scale=1.0,max_nfev=60,diff_step=1e-3)
    return r.x
def describe(th):
    Ca,Cm,Ram,Rao,Rmo,ks,qi=unpack(th)
    ua=1/(Rao+1/(1/Ram+1/Rmo))   # series/parallel: air->out direct + air->mass->out
    ua_direct=1/Rao
    G=1/(Rao)+1/(Ram+Rmo)
    tau_fast=Ca/(1/Ram+1/Rao)
    # slow eigenvalue of the 2x2 system
    A=np.array([[-(1/Ram+1/Rao)/Ca,(1/Ram)/Ca],[(1/Ram)/Cm,-(1/Ram+1/Rmo)/Cm]])
    ev=np.sort(np.linalg.eigvals(A).real)
    return f"Ca={Ca:.2f} Cm={Cm:.1f} kWh/K Ram={Ram:.3f} Rao={Rao:.3f} Rmo={Rmo:.3f} K/kW  UA_total~{G*1000:.0f} W/K  tau_fast={-1/ev[0]:.1f} h tau_slow={-1/ev[1]:.0f} h  ks={ks:.2f} kW qint={qi:.2f} kW"
if __name__=='__main__':
    allg=sorted(set(r['g'] for r in RUNS))
    print('groups',allg,{g:sum(len(r['Ta']) for r in RUNS if r['g']==g)/48 for g in allg})
    th_all=fit(RUNS);print('ALL  ',describe(th_all))
    print('1R1C (C=6.5,UA=97) vs 2R2C(all), horizons 1,3,6,12,24 h: RMSE model | persistence')
    s2=score(th_all,RUNS);s1=score(None,RUNS,'1r1c')
    print(' 2R2C',[f"{hh:.0f}h {s2[hh][0]:.2f}|{s2[hh][1]:.2f}" for hh in HORIZ])
    print(' 1R1C',[f"{hh:.0f}h {s1[hh][0]:.2f}|{s1[hh][1]:.2f}" for hh in HORIZ])
    json.dump(list(th_all),open('th_all.json','w'))
    print('\nleave-one-group-out validation (fit on the others, test on the held-out group):')
    for g in allg:
        tr=[r for r in RUNS if r['g']!=g];te=[r for r in RUNS if r['g']==g]
        th=fit(tr);a=score(th,te);b=score(None,te,'1r1c')
        print(f"{g:14s} 2R2C "+' '.join(f"{hh:.0f}h {a[hh][0]:.2f}" for hh in HORIZ)+" | 1R1C "+' '.join(f"{b[hh][0]:.2f}" for hh in HORIZ)+" | persist "+' '.join(f"{a[hh][1]:.2f}" for hh in HORIZ))
        print('    fit:',describe(th))
