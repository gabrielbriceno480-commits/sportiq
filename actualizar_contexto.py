"""Contexto previo al partido, sin actualizar la base estadística. Python 3.11+.
No publica claves ni descarga artículos completos. GDELT indexa titulares, no verifica bajas.
"""
import os, json, re, time, socket, unicodedata, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parent
UTC=timezone.utc

def dt(s): return datetime.fromisoformat(s.replace('Z','+00:00'))
def utcnow(): return datetime.now(UTC)
def norm(s): return ' '.join(re.findall(r'[a-z0-9]+',unicodedata.normalize('NFKD',s).encode('ascii','ignore').decode().lower()))
def request_json(url,key=None):
    # Do not forward the API key on a redirect.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    headers={'User-Agent':'SportIQ-context/1.5.2','Accept':'application/json'}
    if key: headers['X-API-KEY']=key
    req=urllib.request.Request(url,headers=headers)
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=18) as res:
        raw = res.read(5_000_000)
        return json.loads(raw)

def get_pitch(route,key): return request_json('https://api.pitchapi.dev/v1/'+route,key).get('data')

def clean_lineups(raw,fixture):
    if not isinstance(raw,dict) or raw.get('match_id')!=fixture[0]: return {}
    result={}
    for side,tid in [('home',fixture[4]),('away',fixture[5])]:
        if (raw.get(side+'_team') or {}).get('id')!=tid: continue
        x=raw.get(side) or {}; players=x.get('starters') or []
        if len(players)!=11 or not isinstance(x.get('confirmed'),bool): continue
        if any(not isinstance(p,dict) or not p.get('player_id') or not p.get('name') for p in players): continue
        if len({p['player_id'] for p in players})!=11: continue
        result[tid]={'team':tid,'confirmed':x['confirmed'],'formation':x.get('formation'),'coach':(x.get('coach') or {}).get('name'),'players':[[p['player_id'],p['name'],p.get('position_id'),p.get('shirt_number')] for p in players], 'bench':[[p['player_id'],p['name'],p.get('position_id'),p.get('shirt_number')] for p in (x.get('subs') or []) if isinstance(p,dict) and p.get('player_id') and p.get('name') and p['player_id'] not in {q['player_id'] for q in players}]}
    return result

ALIASES={'Tottenham Hotspur':['Tottenham','Spurs'],'Newcastle United':['Newcastle United','Newcastle'],'Manchester United':['Manchester United','Man United'],'Manchester City':['Manchester City','Man City'],'Brighton & Hove Albion':['Brighton & Hove Albion','Brighton'],'Inter':['Inter Milan','Internazionale','Inter de Milán'],'Milan':['AC Milan'],'Bayern Munich':['Bayern Munich','Bayern München'],'Barcelona':['FC Barcelona','Barcelona'],'Universitario':['Universitario de Deportes','Universitario'],'ADT':['ADT Tarma','Asociación Deportiva Tarma'],'Melgar':['FBC Melgar','Melgar'],'Cusco':['Cusco FC'],'Lyon':['Olympique Lyonnais','Lyon'],'Paris Saint-Germain':['Paris Saint-Germain','PSG']}

def get_news(name,now):
    aliases=ALIASES.get(name,[name]); aliases=[x for x in aliases if len(norm(x))>=4]
    if not aliases: return {'status':'nombre ambiguo','items':[]}
    # Full-text keyword search plus conservative exact name in title. Do not infer injury from headlines.
    query='('+ ' OR '.join('"'+a.replace('"','')+'"' for a in aliases)+') (football OR soccer OR futbol)'
    if len(aliases)==1: query='"'+aliases[0].replace('"','')+'" (football OR soccer OR futbol)'
    params={'query':query,'mode':'artlist','format':'json','maxrecords':25,'timespan':'3d','sort':'DateDesc'}
    data=request_json('https://api.gdeltproject.org/api/v2/doc/doc?'+urllib.parse.urlencode(params,quote_via=urllib.parse.quote))
    if not isinstance(data,dict) or not isinstance(data.get('articles'),list): raise ValueError('Formato no reconocido')
    items=[]; urls=set()
    for a in data['articles']:
        title=str(a.get('title','')).strip(); url=str(a.get('url','')); parsed=urllib.parse.urlparse(url)
        if parsed.scheme not in ('https','http') or not parsed.hostname or parsed.username or parsed.password or url in urls: continue
        if not any(' '+norm(v)+' ' in ' '+norm(title)+' ' for v in aliases): continue
        try: seen=datetime.strptime(a['seendate'],'%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
        except (KeyError,ValueError,TypeError): continue
        if not now-timedelta(days=3)<=seen<=now: continue
        urls.add(url); items.append({'title':title[:300],'url':url,'domain':parsed.hostname,'seen':seen.isoformat()})
    return {'status':'consulta completada','items':sorted(items,key=lambda x:x['seen'],reverse=True)[:6]}

def news_error(exc):
    # Safe diagnostic: never print raw exception, URL, headers or response body.
    if isinstance(exc,urllib.error.HTTPError):
        code=exc.code
        if code==429: return 'GDELT: HTTP 429 (límite de consultas)',True
        if code in (401,403): return f'GDELT: HTTP {code} (acceso rechazado)',True
        if code==503: return 'GDELT: HTTP 503 (servicio no disponible)',True
        return f'GDELT: HTTP {code}',False
    if isinstance(exc,(TimeoutError,socket.timeout)): return 'GDELT: tiempo de espera agotado',False
    if isinstance(exc,urllib.error.URLError):
        if isinstance(exc.reason,(TimeoutError,socket.timeout)): return 'GDELT: tiempo de espera agotado',False
        return 'GDELT: fallo de conexión',False
    if isinstance(exc,json.JSONDecodeError): return 'GDELT: respuesta no JSON',False
    if isinstance(exc,ValueError): return 'GDELT: formato no reconocido',False
    return 'GDELT: error inesperado ('+type(exc).__name__+')',False

def select_news_teams(fixtures,now,budget=24):
    ordered=sorted(fixtures,key=lambda f:(f[3],f[0]))
    priority=ordered[:4]; rest=ordered[4:]
    if rest:
        offset=(int(now.timestamp())//10800)*8 % len(rest)
        rest=rest[offset:]+rest[:offset]
    chosen=[]; seen=set()
    for f in priority+rest:
        pair=list(dict.fromkeys(t for t in f[4:6] if t not in seen))
        if len(seen)+len(pair)>budget: continue
        chosen.extend(pair);seen.update(pair)
    return chosen

def build_context(base,now,key,fetch_pitch=get_pitch,fetch_news=get_news,delay=time.sleep,clock=utcnow):
    out={'schema':1,'snapshot':base['snapshot'],'updated':now.isoformat(),'lineups':{},'news':{},'status':{},'fixture_status':{},'fixture_scope':'Captura histórica; no actualiza el calendario ni las estadísticas.'}
    fixtures=sorted([f for f in base['fixtures'] if now<dt(f[3])<=now+timedelta(hours=48)],key=lambda f:f[3])[:60]
    eligible=[]
    if key:
        for f in fixtures:
            try:
                match=fetch_pitch('matches/'+f[0],key)
                out['fixture_status'][f[0]]='no coincide o no está programado'
                if not isinstance(match,dict) or match.get('id')!=f[0] or (match.get('home_team') or {}).get('id')!=f[4] or (match.get('away_team') or {}).get('id')!=f[5] or dt(match.get('time_utc',''))!=dt(f[3]) or match.get('status') not in ('not_started', 'notstarted', 'scheduled', 'upcoming'): continue
                eligible.append(f)
                out['fixture_status'][f[0]]='coincide con PitchAPI antes del inicio'
                result=clean_lineups(fetch_pitch('matches/'+f[0]+'/lineups',key),f)
                if result: out['lineups'][f[0]]=result
            except Exception: out['fixture_status'].setdefault(f[0],'consulta no disponible')
            delay(.35)
        out['status']['lineups']='consulta intentada; omisiones no equivalen a bajas'
    else:
        # Without secret news may run against the saved schedule but lineup retrieval is disabled.
        eligible=fixtures;out['status']['lineups']='clave no configurada'
        out['fixture_status']={f[0]:'captura sin comprobación actual' for f in fixtures}
    teams={}
    for f in eligible:
        for t in f[4:6]: teams[t]=base['names'][f[1]][t]
    # Preserve the 24-team budget, prioritize the four nearest matches,
    # rotate the remaining matches by three-hour UTC slot. Never split a pair
    # solely because of the budget. No persistent cache; rotation is best effort.
    selected=select_news_teams(eligible,now)
    attempted=0; consecutive_errors=0; stopped=False; diagnostics={}
    for tid in selected:
        if stopped:
            out['news'][tid]={'status':'consulta omitida: fuente suspendida en esta ejecución','items':[]}
            continue
        attempted+=1
        try:
            out['news'][tid]=fetch_news(teams[tid],clock())
            consecutive_errors=0
        except Exception as exc:
            status,stop_now=news_error(exc)
            diagnostics[status]=diagnostics.get(status,0)+1
            out['news'][tid]={'status':status,'items':[]}
            consecutive_errors+=1
            # Stop immediately on access/rate limit, or after 3 consecutive errors.
            # No same-run retry or attempt to circumvent source restrictions.
            stopped=stop_now or consecutive_errors>=3
        print('Noticias:',teams[tid],out['news'][tid]['status'], 'titulares:',len(out['news'][tid]['items']),flush=True)
        if not stopped: delay(6)
    out['status']['news_diagnostics']=diagnostics
    out['status']['news_stopped']=stopped
    for tid in teams:
        if tid not in out['news']:
            out['news'][tid]={'status':'fuera del límite de consultas de esta ejecución','items':[]}
    out['status']['news_eligible_teams']=len(teams)
    out['status']['news_attempted_teams']=attempted
    out['status']['news_success_teams']=sum(v['status']=='consulta completada' for v in out['news'].values())
    out['status']['news_items']=sum(len(v['items']) for v in out['news'].values())
    out['status']['fixtures_considered']=len(fixtures);out['status']['fixtures_eligible']=len(eligible)
    # Time at completion, after source observations; all are still filtered against kickoff on client.
    out['updated']=clock().isoformat()
    return out

def main():
    base=json.loads((ROOT/'fixture_context.json').read_text()); now=utcnow();key=os.environ.get('PITCH_API_KEY','').strip()
    print('SportIQ contexto V1.5.2: diagnóstico de GDELT; alineaciones sin cambios.',flush=True)
    context=build_context(base,now,key);target=ROOT/'site';target.mkdir(exist_ok=True)
    (target/'index.html').write_bytes((ROOT/'index.html').read_bytes())
    (target/'contexto_actual.json').write_text(json.dumps(context,ensure_ascii=False,separators=(',',':')))
    print('Contexto generado. Partidos considerados:',context['status']['fixtures_considered'],'con alineaciones:',len(context['lineups']),'equipos elegibles:',context['status']['news_eligible_teams'],'equipos consultados:',context['status']['news_attempted_teams'],'consultas completadas:',context['status']['news_success_teams'],'titulares:',context['status']['news_items'],flush=True)
if __name__=='__main__': main()
