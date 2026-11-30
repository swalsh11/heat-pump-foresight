"""Fit the two-node (2R2C) building model used by Heat Pump Foresight and validate it leave-one-period-out.

Usage:  python3 tools/fit_2r2c.py records.json [--cm-max 15]

``records.json`` is a list of contiguous runs, each a list of half-hour rows
``[k, room_c, outdoor_c, q_space_kw, solar_idx]`` (k = epoch seconds // 1800; q_space_kw is the heat-meter heat
output with hot-water charges set to 0; solar_idx is max(0, sin(solar elevation)), clear-sky). Build it from your own
recorder/emoncms history; runs must be >= 4 days with no gap longer than 2 hours, and bad sensor readings removed.
Each run is also given a group label from its first month (Jan/Apr/Nov ...) for the held-out validation.

Method: for every run the slow mass temperature Tm is tracked from the room and outdoor readings alone (the mass
equation does not involve the heat input), then 24 h forecasts are rolled out every 6 h from measured state and
measured heat. Parameters minimise the forecast error at 1, 3, 6, 12 and 24 h. Validation refits with one group
held out and scores the forecasts on it, against persistence (hold the starting temperature).
Reference fit (Jan, Apr, Nov data, Cm capped at 15 kWh/K): Ca 3.3, Cm 15, Ram 0.46, Rao 54, Rmo 13 K/kW, UA ~93 W/K,
fast time constant ~1.2 h. The slow time constant is poorly identified (150-300 h): do not trust it.
"""
import json,math,datetime as dt,sys,argparse
import numpy as np
from scipy.optimize import least_squares
_ap=argparse.ArgumentParser();_ap.add_argument('records');_ap.add_argument('--cm-max',type=float,default=15.0)
_args=_ap.parse_args()
recs=json.load(open(_args.records))
DT=0.5; SUB=5; h=DT/SUB
def group(seg):
    d=dt.datetime.fromtimestamp(seg[0][0]*1800,dt.timezone.utc)
    return f'{d.year}-{d.month:02d}'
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
def starts_for(run,warm_days=3,every=12):
    n=len(run['Ta']);return np.arange(warm_days*48,n-48,every)
HORIZ=[2,6,12,24,48]   # half-hour steps: 1h,3h,6h,12h,24h
def forward(run,th,idx,Tm):
    Ad,Bd=disc(th);Ca,Cm,Ram,Rao,Rmo,ks,qi=unpack(th)
    Ta=run['Ta'];To=run['To'];Q=run['Q'];S=run['S']
    x=np.vstack([Ta[idx],Tm[idx]]);out=np.empty((len(idx),48))
    for s_ in range(48):
        u=np.vstack([Q[idx+s_]+ks*S[idx+s_]+qi,To[idx+s_]])
        x=Ad@x+Bd@u
        out[:,s_]=x[0]
    return out
def forward_1r1c(run,idx,C=6.5,UA=0.097):
    Ta=run['Ta'];To=run['To'];Q=run['Q'];ta=Ta[idx].copy();out=np.empty((len(idx),48))
    for s in range(48):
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
lb=np.array([math.log(0.1),math.log(1.5),math.log(0.05),math.log(2.0),math.log(2.0),0.0,-1.0])
ub=np.array([math.log(6.0),math.log(_args.cm_max),math.log(5.0),math.log(300.0),math.log(300.0),6.0,2.0])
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
    return f"Ca={Ca:.2f} Cm={Cm:.1f} kWh/K Ram={Ram:.3f} Rao={Rao:.3f} Rmo={Rmo:.3f} K/kW  UA_total~{G*1000:.0f} W/K  tau_fast={-1/ev[1]:.1f} h tau_slow={-1/ev[0]:.0f} h  ks={ks:.2f} kW qint={qi:.2f} kW"
if __name__=='__main__':
    allg=sorted(set(r['g'] for r in RUNS))
    print('groups',allg,{g:sum(len(r['Ta']) for r in RUNS if r['g']==g)/48 for g in allg})
    th_all=fit(RUNS);print('ALL  ',describe(th_all))
    print('1R1C (C=6.5,UA=97) vs 2R2C(all), horizons 1,3,6,12,24 h: RMSE model | persistence')
    s2=score(th_all,RUNS);s1=score(None,RUNS,'1r1c')
    print(' 2R2C',[f"{hh/2:.0f}h {s2[hh][0]:.2f}|{s2[hh][1]:.2f}" for hh in HORIZ])
    print(' 1R1C',[f"{hh/2:.0f}h {s1[hh][0]:.2f}|{s1[hh][1]:.2f}" for hh in HORIZ])
    json.dump(list(th_all),open('th_all.json','w'))
    print('\nleave-one-group-out validation (fit on the others, test on the held-out group):')
    for g in allg:
        tr=[r for r in RUNS if r['g']!=g];te=[r for r in RUNS if r['g']==g]
        th=fit(tr);a=score(th,te);b=score(None,te,'1r1c')
        print(f"{g:14s} 2R2C "+' '.join(f"{hh/2:.0f}h {a[hh][0]:.2f}" for hh in HORIZ)+" | 1R1C "+' '.join(f"{b[hh][0]:.2f}" for hh in HORIZ)+" | persist "+' '.join(f"{a[hh][1]:.2f}" for hh in HORIZ))
        print('    fit:',describe(th))
