"""Survivor pick model — 'how we pick'.

1. Ratings: fit team strengths to recent bookmaker prices (overround removed),
   lightly pulled toward Opta's preseason points projection.
2. This week: use the actual bookmaker price. A pick only fails on a LOSS (draws are free).
3. Future weeks: model probabilities from the fitted ratings.
4. Season plan: assign each unused team to at most one remaining round (Hungarian
   algorithm on lose-probability), then improve with pairwise swaps.
5. Rank this week's options by lose% now AND by how much using them now hurts the plan.
6. Stress-test the top pick with rating noise and alternate home advantage.
"""
import json, sys, random
from datetime import date
import perf
from fractions import Fraction as F
import numpy as np
from scipy.optimize import minimize, linear_sum_assignment

OUT = sys.argv[1]
FX = sys.argv[2]

TEAMS = ['Arsenal','Villa','Bournemouth','Brentford','Brighton','Chelsea','Coventry','Palace','Everton',
         'Fulham','Hull','Ipswich','Leeds','Liverpool','Man City','Man Utd','Newcastle','Forest','Sunderland','Spurs']
ALIAS = {'Arsenal FC':'Arsenal','Aston Villa FC':'Villa','AFC Bournemouth':'Bournemouth','Brentford FC':'Brentford',
         'Brighton & Hove Albion FC':'Brighton','Chelsea FC':'Chelsea','Coventry City FC':'Coventry',
         'Crystal Palace FC':'Palace','Everton FC':'Everton','Fulham FC':'Fulham','Hull City AFC':'Hull',
         'Ipswich Town FC':'Ipswich','Leeds United FC':'Leeds','Liverpool FC':'Liverpool',
         'Manchester City FC':'Man City','Manchester United FC':'Man Utd','Newcastle United FC':'Newcastle',
         'Nottingham Forest FC':'Forest','Sunderland AFC':'Sunderland','Tottenham Hotspur FC':'Spurs'}

# ---- pool state ----
USED = ['Arsenal','Coventry','Man City','Chelsea','Everton','Man Utd','Spurs','Brentford','Villa','Fulham','Brighton','Leeds','Liverpool']
LIVES = 1
CUR, LAST = 14, 19
HISTORY = [
    {'round':'1–5','team':'Arsenal, Coventry, Man City, Chelsea, Everton','result':'Coventry lost — 1 life gone','lives':2},
    {'round':6,'team':'Man Utd','opp':'Spurs','home':True,'score':'1–1','result':'D','lives':2},
    {'round':7,'team':'Spurs','opp':'Coventry','home':True,'score':'3–1','result':'W','lives':2},
    {'round':8,'team':'Brentford','opp':'Hull','home':False,'score':'1–1','result':'D','lives':2},
    {'round':9,'team':'Villa','opp':'Fulham','home':True,'score':'1–1','result':'D','lives':2},
    {'round':10,'team':'Fulham','opp':'Newcastle','home':True,'score':'1–1','result':'D','lives':2},
    {'round':11,'team':'Brighton','opp':'Hull','home':False,'score':'0–2','result':'L','lives':1},
    {'round':12,'team':'Leeds','opp':'Coventry','home':True,'score':'3–0','result':'W','lives':1},
    {'round':13,'team':'Liverpool','opp':'Sunderland','home':True,'score':'2–1','result':'W','lives':1},
]

# ---- prices ----
def frac(*v):
    p = np.array([1/(float(F(x))+1) for x in v]); return p/p.sum()
def dec(*v):
    p = np.array([1/x for x in v]); return p/p.sum()
def cents(*v):
    p = np.array(v, float); return p/p.sum()
def amer(*v):
    def ip(a): return 100/(a+100) if a > 0 else -a/(-a+100)
    p = np.array([ip(x) for x in v]); return p/p.sum()

MW7 = {('Everton','Chelsea'):frac('11/5','14/5','5/4'),('Brentford','Liverpool'):frac('6/4','11/4','15/8'),
       ('Fulham','Hull'):frac('3/4','3/1','4/1'),('Man City','Ipswich'):frac('5/19','13/2','23/2'),
       ('Newcastle','Villa'):frac('13/10','14/5','21/10'),('Bournemouth','Sunderland'):frac('22/19','13/5','13/5'),
       ('Brighton','Palace'):frac('6/11','18/5','5/1'),('Leeds','Man Utd'):frac('11/8','27/10','2/1'),
       ('Forest','Arsenal'):frac('5/1','3/1','4/6'),('Spurs','Coventry'):frac('1/2','15/4','31/5')}
MW8 = {('Ipswich','Forest'):frac('11/5','13/5','13/10'),('Villa','Man City'):frac('17/5','16/5','8/11'),
       ('Arsenal','Everton'):frac('2/5','19/5','77/10'),('Coventry','Fulham'):frac('19/10','13/5','13/10'),
       ('Chelsea','Spurs'):frac('4/5','16/5','33/10'),('Palace','Newcastle'):frac('15/8','11/4','7/5'),
       ('Hull','Brentford'):frac('17/5','3/1','3/4'),('Liverpool','Brighton'):frac('11/10','3/1','23/10'),
       ('Man Utd','Bournemouth'):frac('6/7','3/1','29/10'),('Sunderland','Leeds'):frac('19/10','12/5','6/4')}
# Round 9: DraftKings (Man City–Brighton and Newcastle–Everton from LetsBetMD, the only full markets)
MW9 = {('Chelsea','Man Utd'):amer(-130,300,310),('Man City','Brighton'):amer(-154,335,360),
       ('Bournemouth','Leeds'):amer(110,240,245),('Brentford','Forest'):amer(105,265,240),
       ('Coventry','Sunderland'):amer(205,230,135),('Hull','Ipswich'):amer(160,240,165),
       ('Spurs','Palace'):amer(-189,350,450),('Villa','Fulham'):amer(100,265,250),
       ('Liverpool','Arsenal'):amer(200,255,125),('Newcastle','Everton'):amer(125,260,200)}
# Round 10: bets.co.za early prices (decimal), 3 Nov; the two closest calls
# (Palace–Liverpool, Fulham–Newcastle) refreshed 5 Nov from Novig exchange prices
MW10 = {('Everton','Coventry'):dec(1.72,3.90,4.75),('Leeds','Spurs'):dec(2.55,3.40,2.70),
        ('Arsenal','Hull'):dec(1.18,8.00,16.00),('Fulham','Newcastle'):cents(47,27,27),
        ('Forest','Man City'):dec(4.75,4.10,1.68),('Brighton','Brentford'):dec(1.93,3.90,3.60),
        ('Palace','Liverpool'):cents(18,23,62),('Ipswich','Bournemouth'):dec(3.60,3.75,1.98),
        ('Sunderland','Chelsea'):dec(3.50,3.60,2.05),('Man Utd','Villa'):dec(2.25,3.70,3.00)}
# Round 11: bet365 via AceOdds (fractional), 13 Nov
MW11 = {('Man City','Fulham'):frac('21/50','15/4','11/2'),('Villa','Sunderland'):frac('8/11','27/10','7/2'),
        ('Bournemouth','Forest'):frac('19/20','5/2','11/4'),('Chelsea','Leeds'):frac('17/20','13/5','29/10'),
        ('Coventry','Palace'):frac('27/20','5/2','15/8'),('Spurs','Ipswich'):frac('8/15','31/10','9/2'),
        ('Newcastle','Arsenal'):frac('19/4','16/5','8/15'),('Hull','Brighton'):frac('19/4','16/5','1/2'),
        ('Liverpool','Man Utd'):frac('7/10','31/10','10/3'),('Brentford','Everton'):frac('1/1','5/2','5/2')}
# Round 12: bet365 via AceOdds (fractional), 26 Nov
MW12 = {('Leeds','Coventry'):frac('12/25','10/3','11/2'),('Man Utd','Brentford'):frac('11/10','11/4','9/4'),
        ('Ipswich','Villa'):frac('11/4','11/4','10/11'),('Everton','Liverpool'):frac('7/2','14/5','3/4'),
        ('Brighton','Newcastle'):frac('4/7','7/2','17/4'),('Palace','Hull'):frac('17/20','11/4','3/1'),
        ('Fulham','Bournemouth'):frac('17/10','23/10','8/5'),('Sunderland','Spurs'):frac('13/5','5/2','21/20'),
        ('Arsenal','Man City'):frac('19/20','13/5','11/4'),('Forest','Chelsea'):dec(2.45,3.40,2.80)}   # bet365 AU via Stats Insider
# Round 13 (midweek): bet365 via AceOdds (fractional), 29 Nov
MW13 = {('Coventry','Ipswich'):frac('6/5','5/2','2/1'),('Chelsea','Palace'):frac('3/5','10/3','7/2'),
        ('Hull','Forest'):frac('29/10','5/2','9/10'),('Liverpool','Sunderland'):frac('4/11','15/4','13/2'),
        ('Man City','Leeds'):frac('13/20','31/10','7/2'),('Villa','Everton'):frac('19/20','13/5','13/5'),
        ('Bournemouth','Brighton'):frac('7/5','5/2','13/8'),('Brentford','Arsenal'):frac('31/10','13/5','5/6'),
        ('Newcastle','Man Utd'):frac('13/10','14/5','17/10'),('Spurs','Fulham'):frac('17/20','5/2','3/1')}
# Round 14: bet365 via AceOdds (fractional), 3 Dec
MW14 = {('Chelsea','Liverpool'):frac('12/5','14/5','1/1'),('Villa','Palace'):frac('2/3','16/5','15/4'),
        ('Bournemouth','Hull'):frac('2/5','4/1','6/1'),('Leeds','Ipswich'):frac('9/20','15/4','21/4'),
        ('Man Utd','Coventry'):frac('12/25','7/2','21/4'),('Forest','Brighton'):frac('9/5','12/5','3/2'),
        ('Brentford','Man City'):frac('12/5','3/1','19/20'),('Everton','Fulham'):frac('27/20','23/10','21/10'),
        ('Newcastle','Sunderland'):frac('7/10','3/1','7/2'),('Spurs','Arsenal'):frac('13/5','12/5','1/1')}
NOW = MW14                 # this week's prices
PRIOR = [MW12, MW13]       # the two rounds before it
CALIB = {}
for w, mw in ((0.6, PRIOR[0]), (0.8, PRIOR[1]), (1.0, NOW)):
    for k, v in mw.items(): CALIB[k] = (v, w)

# Opta preseason projection (Aug 26); teams the article didn't list get the league mean
OPTA = {'Arsenal':74.8,'Man City':68.44,'Liverpool':61.42,'Chelsea':58.48,'Man Utd':55.34,'Brighton':55.21,
        'Newcastle':52.98,'Villa':52.98,'Brentford':52.75,'Everton':51.99,'Palace':45.81,'Ipswich':45.44,
        'Forest':44.44,'Coventry':44.25,'Hull':44.10,'Fulham':43.37,'Sunderland':43.02}
mu = np.mean(list(OPTA.values()))
Z = np.array([(OPTA.get(t, mu) - mu) / 10 for t in TEAMS])

sig = lambda x: 1/(1+np.exp(-x))
def probs(rh, ra, h, c):
    d = rh - ra + h; pH = sig(d - c); pA = sig(-d - c); return pH, 1 - pH - pA, pA

IDX = {t:i for i,t in enumerate(TEAMS)}
def fit(lam=0.05, calib=None):
    CAL = calib if calib is not None else CALIB
    n = len(TEAMS)
    def err(x):
        r = x[:n]; h, c, s = x[n:]
        e = 0
        for (a,b),(p,w) in CAL.items():
            e += w*np.sum((np.array(probs(r[IDX[a]], r[IDX[b]], h, c)) - p)**2)
        return e + lam*np.sum((r - s*Z)**2) + 10*np.mean(r)**2
    x0 = np.concatenate([Z*0.8, [0.25, 0.55, 0.8]])
    res = minimize(err, x0, method='L-BFGS-B')
    r = res.x[:n]; h, c, s = res.x[n:]
    resid = np.sqrt(sum(w*np.sum((np.array(probs(r[IDX[a]], r[IDX[b]], h, c)) - p)**2)
                        for (a,b),(p,w) in CAL.items()) / (3*len(CAL)))
    return {t:float(r[IDX[t]]) for t in TEAMS}, float(h), float(c), float(resid)

# ---- fixtures ----
d = json.load(open(FX)); FIX = {}
for x in d['matches']:
    rd = int(x['round'].split()[-1])
    if CUR <= rd <= LAST:
        a, b = ALIAS[x['team1']], ALIAS[x['team2']]
        FIX[(rd,a)] = (b, True, x['date']); FIX[(rd,b)] = (a, False, x['date'])
ROUNDS = list(range(CUR, LAST+1))
AVAIL = [t for t in TEAMS if t not in USED]

# ---- results model (team performance) ----
RESULTS = perf.load(sys.argv[3] if len(sys.argv) > 3 else 'results.csv')
GP_SET = {'goal_w':0.3, 'half_life':120.0, 'ridge':2.0}   # chosen by backtest.py
ASOF = date(2026, 12, 3)
GP = perf.fit(RESULTS, TEAMS, ASOF, **GP_SET)
PG = {}
for (rd, t), (o, home, _) in FIX.items():
    if home: PG[(t, o)] = perf.wdl(GP, t, o)
FORM = perf.form(RESULTS, TEAMS)

def blended(R, h, c, home, away, bw):
    pm = np.array(probs(R[home], R[away], h, c)); pg = np.array(PG[(home, away)])
    return tuple(bw*pm + (1-bw)*pg)

# How much to trust each model: fit the odds model on rounds 7-8 only, then see which
# mix best predicts round 9's prices (which neither model has seen).
_R0, _h0, _c0, _ = fit(calib={k:v for k,v in CALIB.items() if any(k in mw for mw in PRIOR)})
BLEND_CHECK = []
for w in np.arange(0, 1.0001, 0.05):
    sse = sum(np.sum((np.array(blended(_R0, _h0, _c0, a, b, w)) - p)**2) for (a,b),p in NOW.items())
    BLEND_CHECK.append((float(w), float(np.sqrt(sse/30))))
BW = min(BLEND_CHECK, key=lambda x: x[1])[0]
print('blend check (odds-model weight, rms error vs current odds):',
      [(round(w,2), round(e,4)) for w,e in BLEND_CHECK if abs(w*20 - round(w*20)) < 1e-6 and round(w*20) % 4 == 0], '-> weight', BW)

def outcome(R, h, c, rd, t):
    o, home, _ = FIX[(rd,t)]
    if rd == CUR:
        H, D, A = NOW[(t,o) if home else (o,t)]
    else:
        H, D, A = blended(R, h, c, t, o, BW) if home else blended(R, h, c, o, t, BW)
    return (float(H), float(D), float(A)) if home else (float(A), float(D), float(H))  # (win, draw, lose) for t

def lose_matrix(R, h, c):
    return {(t,rd): outcome(R,h,c,rd,t)[2] for t in AVAIL for rd in ROUNDS}

def survival(plan, L):
    """plan: {round: team}. Returns (expected rounds survived, P(alive at end), dist of lives left)."""
    dist = np.zeros(LIVES+1); dist[LIVES] = 1.0; tot = 0.0
    for rd in ROUNDS:
        p = L[(plan[rd], rd)]; new = np.zeros(LIVES+1)
        for k in range(1, LIVES+1):
            new[k] += dist[k]*(1-p); new[k-1] += dist[k]*p
        new[0] += dist[0]; dist = new; tot += 1 - dist[0]
    return tot, 1 - dist[0], dist

def solve(L, force=None):
    teams = AVAIL; nR = len(ROUNDS)
    C = np.zeros((len(teams), max(nR, len(teams))))
    for i,t in enumerate(teams):
        for j,rd in enumerate(ROUNDS): C[i,j] = L[(t,rd)]
    if force:
        i = teams.index(force); C[i,:] += 10; C[i,0] -= 10; C[:,0] += 10; C[i,0] -= 10
    ri, ci = linear_sum_assignment(C)
    plan = {ROUNDS[j]: teams[i] for i,j in zip(ri,ci) if j < nR}
    # pairwise swap / substitute improvement on expected rounds survived
    best = survival(plan, L)[0]; improved = True
    while improved:
        improved = False
        for a in ROUNDS:
            if force and a == CUR: continue
            for b in ROUNDS:
                if b <= a or (force and b == CUR): continue
                p2 = dict(plan); p2[a], p2[b] = plan[b], plan[a]
                v = survival(p2, L)[0]
                if v > best + 1e-9: plan, best, improved = p2, v, True
            for t in teams:
                if t in plan.values(): continue
                if force and a == CUR: continue
                p2 = dict(plan); p2[a] = t
                v = survival(p2, L)[0]
                if v > best + 1e-9: plan, best, improved = p2, v, True
    return plan

def rank_week(R, h, c):
    L = lose_matrix(R, h, c)
    rows, plans = [], {}
    for t in AVAIL:
        p = solve(L, force=t); s = survival(p, L); plans[t] = p
        w, dr, lo = outcome(R, h, c, CUR, t)
        rows.append({'team':t, 'win':w, 'draw':dr, 'lose':lo, 'expRounds':s[0], 'pEnd':s[1],
                     'plan':[{'round':rd,'team':p[rd],'lose':L[(p[rd],rd)]} for rd in ROUNDS]})
    rows.sort(key=lambda r: -r['expRounds'])
    best = rows[0]['expRounds']
    for r in rows: r['planCost'] = best - r['expRounds']   # expected rounds given up vs the best start
    base = plans[rows[0]['team']]
    return rows, base, L, survival(base, L)

R, h, c, resid = fit()
rows, plan, L, S = rank_week(R, h, c)
top = rows[0]['team']

# ---- stress tests ----
stress = []
def top_pick(Rx, hx, cx):
    return rank_week(Rx, hx, cx)[0][0]['team']
for hh in (h - 0.12, h + 0.12):
    stress.append({'label':'Home advantage %s' % ('lower' if hh < h else 'higher'), 'pick':top_pick(R, hh, c)})
_bw = BW
for label, wv in (('Odds model only', 1.0), ('Results model only', 0.0)):
    BW = wv; stress.append({'label':label, 'pick':top_pick(R, h, c)})
BW = _bw
random.seed(7); np.random.seed(7); N = 60; hits = {}
for _ in range(N):
    Rx = {t: R[t] + np.random.normal(0, 0.15) for t in TEAMS}
    tp = top_pick(Rx, h, c); hits[tp] = hits.get(tp, 0) + 1
mc = sorted(({'team':k,'share':v/N} for k,v in hits.items()), key=lambda x:-x['share'])

# ---- export ----
grid = []
for t in AVAIL:
    grid.append({'team':t, 'cells':[{'round':rd, 'opp':FIX[(rd,t)][0], 'home':FIX[(rd,t)][1],
                                      'lose':L[(t,rd)]} for rd in ROUNDS]})
out = {
    'updated':'2026-12-03', 'round':CUR, 'lastRound':LAST, 'lives':LIVES, 'livesStart':3,
    'entrants':104, 'used':USED, 'available':AVAIL, 'history':HISTORY,
    'rules':['3 lives; a loss costs one','Draws are free','Each team once per half-season (rounds 1–19)'],
    'thisWeek':[{**r,
                 'opp':FIX[(CUR,r['team'])][0], 'home':FIX[(CUR,r['team'])][1], 'date':FIX[(CUR,r['team'])][2]}
                for r in rows],
    'plan':[{'round':rd, 'team':plan[rd], 'opp':FIX[(rd,plan[rd])][0], 'home':FIX[(rd,plan[rd])][1],
             'lose':L[(plan[rd],rd)]} for rd in ROUNDS],
    'skipped':[t for t in AVAIL if t not in plan.values()],
    'survival':{'expRounds':S[0], 'pEnd':S[1], 'livesLeft':{str(k):float(S[2][k]) for k in range(LIVES+1)}},
    'grid':grid, 'ratings':sorted(({'team':t,'r':R[t]} for t in TEAMS), key=lambda x:-x['r']),
    'model':{'homeAdv':h, 'drawWidth':c, 'fitError':resid, 'calibMatches':len(CALIB), 'blend':BW,
             'resultsMatches':len(RESULTS), 'resultsSettings':GP_SET, 'blendCheck':BLEND_CHECK},
    'stress':{'scenarios':stress, 'monteCarlo':mc, 'runs':N},
    # everything the page needs to re-plan for any player's used teams / lives / draw rule
    'engine':{
        'blend':BW, 'goals':GP, 'form':FORM,
        'round':CUR, 'last':LAST, 'teams':TEAMS, 'h':h, 'c':c, 'homeShift':0.12, 'noise':0.15, 'runs':N,
        'ratings':{t:R[t] for t in TEAMS},
        'fixtures':{t:[{'round':rd, 'opp':FIX[(rd,t)][0], 'home':FIX[(rd,t)][1], 'date':FIX[(rd,t)][2]}
                       for rd in ROUNDS] for t in TEAMS},
        'market':{t:list(outcome(R, h, c, CUR, t)) for t in TEAMS},
    },
    'sources':[{'title':'Round 14 odds, bet365 (AceOdds)','url':'https://www.aceodds.com/football/premiership.html'},
               {'title':'openfootball 2026-27 fixtures','url':'https://github.com/openfootball/football.json'},
               {'title':'Opta preseason projection (SI)','url':'https://www.si.com/soccer/supercomputer-predicts-final-2026-27-premier-league-table-arsenal-perfect-start'},
               {'title':'Liverpool 2–1 Sunderland (Premier League)','url':'https://www.premierleague.com/en/news/4581407/sunliv-report'},
               {'title':'Season results and shots (Football-Data)','url':'https://www.football-data.co.uk/englandm.php'}],
}
json.dump(out, open(OUT,'w'), indent=1)
print('fit: h=%.3f c=%.3f resid=%.4f' % (h, c, resid))
for r in rows:
    print('%-11s v %-11s %s  W%.2f D%.2f L%.2f  cost %+.3f  expR %.2f' % (r['team'], FIX[(CUR,r['team'])][0],
          'H' if FIX[(CUR,r['team'])][1] else 'A', r['win'], r['draw'], r['lose'], -r['planCost'], r['expRounds']))
print('plan:', [(p, plan[p], round(L[(plan[p],p)],2)) for p in ROUNDS], 'skip', out['skipped'])
print('survival', S[0], S[1], S[2])
print('stress', stress, mc)
