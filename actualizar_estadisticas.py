"""SportIQ V1.7: actualiza seis ligas nacionales, conserva historial y publica copia.
Usa PITCH_API_KEY solo en servidor. Sin dependencias externas.
"""
import os, json, math, re, hashlib, time, urllib.parse, urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path
from copy import deepcopy
from itertools import groupby
from actualizar_contexto import get_pitch, build_context, clean_lineups
ROOT=Path(__file__).resolve().parent
UTC=timezone.utc
LEAGUES={'Premier_League':('l_4WFCIZ','2026/2027'),'LaLiga':('l_0ErfuF','2026/2027'),'Serie_A':('l_0ALvwF','2026/2027'),'Bundesliga':('l_1Isor4','2026/2027'),'Ligue_1':('l_3FJFUl','2026/2027'),'Liga_1':('l_3uNwVX','2026')}
FIELDS=['expected_goals','corners','yellow_cards','red_cards','fouls','total_shots','ShotsOnTarget','keeper_saves']
UPCOMING={'not_started','notstarted','scheduled','upcoming'}
ID=re.compile(r'^[mtp]_[A-Za-z0-9]+$')
def dt(s): return datetime.fromisoformat(s.replace('Z','+00:00'))
def dump(x): return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def js(x): return dump(x).replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
def write(path,x):
    tmp=path.with_suffix('.tmp');tmp.write_text(dump(x),encoding='utf-8');tmp.replace(path)
def extract(html,name):
    a=html.index('const '+name+'=')+len('const '+name+'=');v,n=json.JSONDecoder().raw_decode(html[a:]);return v,a,a+n
def num(x):
    if isinstance(x,bool) or x is None:return None
    try: v=float(x)
    except (ValueError,TypeError):return None
    return v if math.isfinite(v) and v>=0 else None
def image(x):return x if isinstance(x,str) and re.fullmatch(r'https://cdn\.pitchapi\.dev/images/[A-Za-z0-9/._-]+',x) else None
def identity(x,m,key='id'):
    return isinstance(x,dict) and x.get(key)==m['id'] and all((x.get(s+'_team') or {}).get('id')==m[s+'_team']['id'] for s in ('home','away'))
def valid_calendar(raw,l,now):
    lid,season=LEAGUES[l]
    if not isinstance(raw,dict) or raw.get('league',{}).get('id')!=lid or raw['league'].get('season')!=season:raise ValueError('liga/temporada')
    ms=raw.get('matches');ids=set()
    if not isinstance(ms,list) or not ms:raise ValueError('calendario vacío')
    for m in ms:
        if not ID.fullmatch(m['id']) or m['id'] in ids:raise ValueError('ID duplicado/inválido')
        ids.add(m['id']);dt(m['time_utc']);datetime.strptime(m['date'],'%Y-%m-%d')
        if any(not ID.fullmatch(m[s+'_team']['id']) or not m[s+'_team']['name'] for s in ('home','away')) or m['home_team']['id']==m['away_team']['id']:raise ValueError('equipo inválido')
        if m['status']=='finished' and (any(num(m.get('score_'+s)) is None or not num(m['score_'+s]).is_integer() for s in ('home','away')) or dt(m['time_utc'])>now):raise ValueError('marcador/fecha inválido')
    return ms

def normalize(l,m,summary,stats,players,lineups,shots,events):
    if not identity(summary,m) or summary.get('status')!='finished' or summary.get('season')!=LEAGUES[l][1] or summary.get('league',{}).get('id')!=LEAGUES[l][0] or summary.get('date')!=m['date'] or dt(summary['time_utc'])!=dt(m['time_utc']) or any(summary.get('score_'+s)!=m.get('score_'+s) for s in ('home','away')):raise ValueError('resumen no coincide')
    if not identity(stats,m,'match_id') or not identity(lineups,m,'match_id') or not isinstance(shots,dict) or shots.get('match_id')!=m['id'] or not isinstance(players,list) or not players:raise ValueError('detalle incompleto')
    h,a=[m[s+'_team']['id'] for s in ('home','away')];mid=m['id'];date=m['date'];v={k:[None,None] for k in FIELDS};v['goals']=[m['score_home'],m['score_away']]
    seen={}
    for p in stats.get('periods',[]):
        if p.get('period')!='All':continue
        for g in p.get('groups',[]):
            for x in g.get('items',[]):
                k=x.get('key')
                if k not in FIELDS:continue
                val=[num(x.get(s)) for s in ('home','away')]
                if k in seen and val!=seen[k]:v[k]=[None,None]
                elif k not in seen:v[k]=val
                seen[k]=val
    if not any(v[k][0] is not None for k in FIELDS):raise ValueError('sin estadísticas colectivas')
    lu=clean_lineups(lineups,[mid,l,date,m['time_utc'],h,a]); rosters={};lines={};coverage={};pnames={};photos={};rows=[];seenp=set();shotcounts={}
    for period in shots.get('periods',[]):
        for s in period.get('shots',[]):
            q=(s.get('team_id'),(s.get('player') or {}).get('id'));shotcounts[q]=shotcounts.get(q,0)+1
    for t in (h,a):
        x=lu.get(t)
        if x and x['confirmed']:
            rosters[t]=x['players'];lines[t]=[x['coach'],x['formation'],[p[0] for p in x['players']]]
    for p in players:
        pl=p.get('player') or {};pid=pl.get('id');t=p.get('team_id');q=(t,pid)
        if t not in (h,a) or not isinstance(pid,str) or not ID.fullmatch(pid) or q in seenp:raise ValueError('jugador inválido/duplicado')
        seenp.add(q);pnames[pid]=pl.get('name') or pid
        if image(pl.get('image_url')):photos[pid]=pl['image_url']
        vals={};conflict=set()
        for g in p.get('stats') or []:
            for x in (g.get('stats') or {}).values():
                k=x.get('key');z=num((x.get('stat') or {}).get('value'))
                if k in vals and vals[k]!=z:conflict.add(k)
                vals[k]=z
        for k in conflict:vals[k]=None
        mins=vals.get('minutes_played');x=lu.get(t) or {};starter=next((z for z in x.get('players',[]) if z[0]==pid),None);sub=next((z for z in x.get('bench',[]) if z[0]==pid),None)
        if not mins:continue
        role='Titular' if starter else 'Suplente' if sub else 'Desconocido';pos=num((starter or sub or [None,None,None])[2]);confirmed=t in lines and role!='Desconocido'
        keys=['total_shots','ShotsOnTarget','saves','fouls','was_fouled'];vs=[vals.get(k) for k in keys];orig=['EXPLICITO' if z is not None else 'SIN_DATO' for z in vs]
        if l=='Liga_1':vs[1]=None;orig[1]='SIN_DATO_DIRECTO_O_INCOMPATIBLE'
        if role!='Titular' or pos!=11:vs[2]=None;orig[2]='FUERA_DE_ROL_PORTERO_TITULAR'
        rows.append([t,pid,[date,mid,role,mins,pos,confirmed,*vs,*orig]])
    for i,t in enumerate((h,a)):
        rr=[r for tt,_,r in rows if tt==t]; played={pid for tt,pid,r in rows if tt==t};x=lu.get(t) or {};listed={p[0] for p in x.get('players',[])+x.get('bench',[])};complete=t in lines and set(lines[t][2])<=played and played<=listed
        if complete:coverage[t]=[sorted(played),sorted(listed)]
        for col,field in [(6,'total_shots'),(7,'ShotsOnTarget'),(8,'keeper_saves'),(9,'fouls')]:
            if col==8:continue # preserve explicit keeper stats; no inference from team saves
            if col==7 and l=='Liga_1':continue
            total=v[field][i];known=sum(r[col] for r in rr if r[col] is not None)
            if total is not None and known>total:
                for r in rr:r[col]=None;r[col+5]='DISCREPANCIA_COLECTIVA'
            elif complete and total is not None and known==total:
                for tt,pid,r in rows:
                    if tt!=t or r[col] is not None:continue
                    if col in (6,7) and shotcounts.get((t,pid),0)>0:continue
                    r[col]=0;r[col+5]='CERO_DEDUCIDO_CONCILIACION'
    if not all(t in coverage for t in (h,a)):raise ValueError('cobertura individual/once incompleta')
    # Preserve normalized metrics and response hashes, not full raw events or credentials.
    return {'row':{'l':l,'id':mid,'d':date,'h':h,'a':a,'v':v,'e':None},'players':rows,'names':pnames,'photos':photos,'lineups':lines,'rosters':rosters,'coverage':coverage,'source_hashes':{k:hashlib.sha256(dump(z).encode()).hexdigest() for k,z in zip(('summary','stats','players','lineups','shots','events'),(summary,stats,players,lineups,shots,events))}}

def elo_rebuild(rows):
    ratings={}
    for (_, _),group in groupby(sorted(rows,key=lambda r:(r['l'],r['d'],r['id'])),key=lambda r:(r['l'],r['d'])):
        batch=list(group);delta={}
        for r in batch:
            l,h,a=r['l'],r['h'],r['a'];kh=(l,h);ka=(l,a);rh=ratings.get(kh,1500);ra=ratings.get(ka,1500);g=r['v']['goals'];ex=1/(1+10**((ra-rh-65)/400));score=1 if g[0]>g[1] else 0 if g[0]<g[1] else .5;diff=20*(score-ex);r['e']=[rh,ra,ex,score,rh+diff,ra-diff];delta[kh]=delta.get(kh,0)+diff;delta[ka]=delta.get(ka,0)-diff
        for k,v in delta.items():ratings[k]=ratings.get(k,1500)+v
        for r in batch:r['e'][4]=ratings[(r['l'],r['h'])];r['e'][5]=ratings[(r['l'],r['a'])]

def merge(html,state,now):
    d,_,_=extract(html,'DATA');meta,_,_=extract(html,'META14');rosters,_,_=extract(html,'ROSTERS');by={r['id']:r for r in d['rows']};pending={};fixtures=[];scores={};status={};conflicts=[]
    for l in LEAGUES:
        cal=state['calendars'].get(l,{});ms=cal.get('matches',[]);status[l]={'checked':cal.get('checked'),'pending':[],'conflicts':[],'overdue':[],'metric_missing':{k:[] for k in FIELDS}};d['names'].setdefault(l,{})
        for m in ms:
            mid=m['id'];h,a=[m[s+'_team']['id'] for s in ('home','away')];date=m['date'];fixtures.append([mid,l,date,m['time_utc'],h,a]);scores[mid]={'status':m['status'],'score':[m.get('score_home'),m.get('score_away')]}
            for side in ('home','away'):
                t=m[side+'_team'];d['names'][l][t['id']]=t['name'];
                if image(t.get('image_url')):meta['logos'][t['id']]=t['image_url']
            if m['status']!='finished':
                if dt(m['time_utc'])<now-timedelta(hours=3) and m['status'] not in ('postponed','cancelled','canceled'):status[l]['overdue'].append(date)
                if mid in by:status[l]['conflicts'].append(date)
                continue
            if mid in by:
                r=by[mid]
                if (r['l'],r['d'],r['h'],r['a'],r['v']['goals'])!=(l,date,h,a,scores[mid]['score']):status[l]['conflicts'].append(date)
                continue
            rec=state['records'].get(mid)
            if rec and (rec['row']['l'],rec['row']['d'],rec['row']['h'],rec['row']['a'],rec['row']['v']['goals'])==(l,date,h,a,scores[mid]['score']):
                r=deepcopy(rec['row']);d['rows'].append(r);by[mid]=r;d['lineups'][mid]=rec['lineups'];rosters[mid]=rec['rosters'];meta['coverage'][mid]=rec['coverage'];d['playerNames'].update(rec['names']);meta['photos'].update(rec['photos'])
                for t,pid,pr in rec['players']:d['players'].setdefault(l,{}).setdefault(t,{}).setdefault(pid,[]).append(pr)
            else:
                status[l]['pending'].append(date);pending[mid]=m
                # Scores can update standings immediately; details remain explicitly unknown.
                r={'l':l,'id':mid,'d':date,'h':h,'a':a,'v':{**{k:[None,None] for k in FIELDS},'goals':scores[mid]['score']},'e':None};d['rows'].append(r);by[mid]=r
        # Missing historical IDs from a returned calendar are a coverage warning, not a deletion.
        ids={m['id'] for m in ms}
        status[l]['conflicts']+= [r['d'] for r in d['rows'] if r['l']==l and r['id'] not in ids]
    for r in d['rows']:
        for k in FIELDS:
            if any(x is None for x in r['v'][k]):status[r['l']]['metric_missing'][k].append(r['d'])
    d['rows'].sort(key=lambda r:(r['d'],r['id']));elo_rebuild(d['rows'])
    for l in d['players'].values():
        for t in l.values():
            for p in t.values():p.sort(key=lambda r:(r[0],r[1]))
    d['fixtures']=sorted(fixtures,key=lambda f:(f[3],f[0]));d['fixtureStatus']=scores;d['freshness']=status;d['snapshot']=now.isoformat();d['summary']={l:{'n':sum(r['l']==l for r in d['rows']),'last':max((r['d'] for r in d['rows'] if r['l']==l),default='—')} for l in LEAGUES};d['sourceHashes']['historial_auto']=hashlib.sha256(dump(state['records']).encode()).hexdigest()
    return d,meta,rosters,status

def render(html,d,meta,rosters,now):
    for name,obj in [('DATA',d),('META14',meta),('ROSTERS',rosters)]:
        _,a,b=extract(html,name);html=html[:a]+js(obj)+html[b:]
    stamp=(now-timedelta(hours=5)).strftime('%d/%m/%Y %H:%M')
    html=html.replace('V1.5 · BETA','V1.7 · BETA').replace('Interfaz V1.5','Interfaz V1.7')
    html=re.sub(r'<div class="stamp">.*?</div>',f'<div class="stamp">Página generada<br><strong>{stamp} Perú</strong><br>Consulta por liga más abajo</div>',html,count=1)
    html=re.sub(r'<div class="notice">Captura histórica.*?</div>', '<div class="notice" id="autoStatus">Actualización periódica, no en vivo. Los datos pendientes o antiguos bloquean las estimaciones recientes. Modelo experimental.</div>',html,count=1)
    html=html.replace('6 ligas · 1.018 partidos históricos',f'6 ligas · {len(d["rows"]):,} partidos con marcador'.replace(',','.'))
    today=(now-timedelta(hours=5)).date().isoformat();html=re.sub(r'(id="fixtureDate" type="date" value=")[^"]+',r'\g<1>'+today,html,count=1)
    html=html.replace('Elige un partido de la captura histórica. Horarios en Perú (UTC−5). No confirma programación actual.', 'Calendario consultado periódicamente. Horarios de Perú (UTC−5).').replace('encuentros de la captura','encuentros del calendario').replace('No hay partidos en esta fecha de la captura.','No hay partidos en esta fecha del calendario.')
    guard="""function freshReason(l,date,field){const s=DATA.freshness[l];if(!s)return 'Sin control de actualización';if(!s.checked||Date.now()-Date.parse(s.checked)>3*3600000)return 'Calendario sin comprobar en las últimas 3 horas';if(s.pending.some(x=>x<date)||s.conflicts.some(x=>x<=date)||s.overdue.some(x=>x<=date))return 'Hay partidos pendientes de datos o de revisión';if(field&&s.metric_missing[field]?.some(x=>x<date&&Date.parse(date)-Date.parse(x)<=7*86400000))return 'Faltan datos recientes de esta estadística';return '';}\nfunction fixtureResult(f){const s=DATA.fixtureStatus[f[0]];return s?.status==='finished'?'Final '+s.score.join('–'):s?.status==='not_started'?'Programado':s?.status||'Sin estado';}\n"""
    html=html.replace('function model(rows,h,a,f,k){',guard+'function model(rows,h,a,f,k){\n if(freshReason(rows[0]?.l,$("cut").value,f))return null;',1)
    html=html.replace("if(metric==='AlArco'&&l==='Liga_1'", "if(freshReason(l,date)){result.reason=freshReason(l,date);return result;}\nif(metric==='AlArco'&&l==='Liga_1'",1)
    html=html.replace("let err=h===a?", "$('autoStatus').textContent=(freshReason(l,d)?'Estimaciones bloqueadas: '+freshReason(l,d):'Calendario consultado; modelos experimentales')+' · Última consulta de '+leagues[l]+': '+(DATA.freshness[l].checked?new Date(DATA.freshness[l].checked).toLocaleString('es-PE',{timeZone:'America/Lima'}):'sin confirmar')+' · Pendientes de detalle: '+DATA.freshness[l].pending.length+'. No es información en vivo.';let err=h===a?",1)
    html=html.replace("Aún no hay suficientes partidos con datos para estimar esta probabilidad.","Sin estimación: revisa el estado de actualización o la cobertura de datos.")
    html=html.replace("${esc(t?.slice(5,10)||'')}</small>","${esc(fixtureResult(f))}</small>",1)
    html=html.replace("${DATA.names[l][x[5]]}`,x[0]", "${DATA.names[l][x[5]]} · ${fixtureResult(x)}`,x[0]",1)
    html=html.replace("function standingsPanel14(){","function standingsPanel14(){",1)
    html=html.replace("const tableRows=t.map(z=>","const current=standings14(DATA.rows.filter(r=>r.l===l),n);const tableRows=t.map(z=>",1)
    html=html.replace("$('standingsContent').innerHTML=`<p class=\"hint\">","$('standingsContent').innerHTML=`<details open><summary>Clasificación actual de la base (incluye últimos finales)</summary><div class=\"scroll\">${table(['Pos.','Equipo','PJ','Pts.'],current.map(z=>[z.pos,n[z.id],z.pj,z.pts]))}</div><p class=\"hint\">Tabla reconstruida, no oficial. Puede faltar información si la consulta está pendiente.</p></details><h3>Clasificación antes del encuentro</h3><p class=\"hint\">",1)
    html=html.replace("r.v.corners.join('–')","r.v.corners.map(x=>x??'—').join('–')")
    html=html.replace("fuente:'GDELT'","fuente:'Eyefootball RSS'").replace('Titulares de GDELT de las últimas 72 horas.','Titulares de Eyefootball de las últimas 72 horas (RSS).').replace('Fecha de detección, no necesariamente de publicación.','Fecha de publicación indicada por la fuente.').replace(' · Detectado ${esc(x.seen)}',' · Publicado ${esc(x.seen)}')
    html=html.replace('refreshContext15();\n</script>', "refreshContext15();\nlet lastFresh17=freshReason($('league').value,$('cut').value);setInterval(()=>{const current=freshReason($('league').value,$('cut').value);if(current!==lastFresh17){lastFresh17=current;extraKey=null;render();}},60000);\n</script>")
    return html

def run(root=ROOT,fetch=get_pitch,now=None,context_builder=build_context,limit=12):
    now=now or datetime.now(UTC);key=os.environ.get('PITCH_API_KEY','').strip()
    if not key:raise RuntimeError('Falta PITCH_API_KEY')
    html=(root/'index.html').read_text(encoding='utf-8');base,_,_=extract(html,'DATA');baseids={r['id'] for r in base['rows']};sp=root/'historial_auto.json';state=json.loads(sp.read_text(encoding='utf-8'));assert state['schema']==1
    stopped=False;todo=[];new=0;errors=0
    for l,(lid,season) in LEAGUES.items():
        if stopped:
            state['calendars'].setdefault(l,{})['checked']=None;continue
        try:
            raw=fetch(f'leagues/{lid}/matches?season={urllib.parse.quote(season,safe="")}&status=all',key);ms=valid_calendar(raw,l,now);state['calendars'][l]={'checked':now.isoformat(),'matches':ms};print(l,'calendario',len(ms),flush=True)
        except Exception as e:
            print(l,'consulta fallida',type(e).__name__,getattr(e,'code',''),flush=True);errors+=1
            if getattr(e,'code',None) in (401,403,429):stopped=True
            # Fail closed even if previous calendar was recent.
            state['calendars'].setdefault(l,{})['checked']=None
    for l,cal in state['calendars'].items():
        if not cal.get('checked'):continue
        for m in cal.get('matches',[]):
            if m['status']!='finished' or m['id'] in baseids:continue
            old=state['records'].get(m['id']);r=old['row'] if old else None
            if not r or (r['d'],r['h'],r['a'],r['v']['goals'])!=(m['date'],m['home_team']['id'],m['away_team']['id'],[m['score_home'],m['score_away']]):todo.append((state['attempts'].get(m['id'],0),m['time_utc'],l,m))
    todo.sort(key=lambda x:x[1],reverse=True);todo.sort(key=lambda x:x[0])
    for _,__,l,m in todo[:limit]:
        if stopped:break
        mid=m['id'];route='matches/'+mid
        try:
            detail=[fetch(route+s,key) for s in ('','/stats','/players','/lineups','/shots','/events')];state['records'][mid]=normalize(l,m,*detail);state['attempts'].pop(mid,None);new+=1;print('Guardado',l,mid,flush=True)
        except Exception as e:
            errors+=1;state['attempts'][mid]=state['attempts'].get(mid,0)+1;print('Pendiente',l,mid,type(e).__name__,getattr(e,'code',''),flush=True)
            if getattr(e,'code',None) in (401,403,429):stopped=True
    d,meta,rosters,status=merge(html,state,now);site=root/'site';site.mkdir(exist_ok=True)
    ctx=state.get('context');fixtures={f[0]:f for f in d['fixtures']}
    if not stopped and (not ctx or now-dt(ctx['updated'])>=timedelta(hours=3)):
        try:
            ctx=context_builder({'snapshot':d['snapshot'],'fixtures':[f for f in d['fixtures'] if d['fixtureStatus'][f[0]]['status'] in UPCOMING],'names':d['names']},now,key);state['context']=ctx;state['context_fixtures']={mid:fixtures[mid] for mid in ctx['fixture_status'] if mid in fixtures}
        except Exception as e:print('Contexto no renovado',type(e).__name__,flush=True)
    if ctx:
        ctx=deepcopy(ctx);ctx['snapshot']=d['snapshot'];ctx['lineups']={mid:x for mid,x in ctx['lineups'].items() if fixtures.get(mid)==state.get('context_fixtures',{}).get(mid) and d['fixtureStatus'][mid]['status'] in UPCOMING};write(site/'contexto_actual.json',ctx)
    (site/'index.html').write_text(render(html,d,meta,rosters,now),encoding='utf-8');write(site/'estado_actualizacion.json',{'generated':now.isoformat(),'new':new,'errors':errors,'leagues':status,'matches':len(d['rows'])});write(sp,state)
    print('FIN:',len(d['rows']),'marcadores;',len(state['records']),'detalles incrementales;',sum(len(s['pending']) for s in status.values()),'pendientes;',errors,'errores',flush=True)
    return d
if __name__=='__main__':run()
