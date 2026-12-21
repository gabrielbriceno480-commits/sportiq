"""Contexto previo al partido, sin actualizar la base estadística. Python 3.11+.
No publica claves ni descarga artículos completos. Eyefootball RSS: titulares enlazados, no verifica bajas. GDELT desactivado.
"""
import os, json, re, time, socket, unicodedata, urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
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
    headers={'User-Agent':'SportIQ-context/1.5.3','Accept':'application/json'}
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

# Public RSS feed with explicit republication permission when linking to originals:
# https://www.eyefootball.com/rss/termsofuse.php
RSS_URL='https://www.eyefootball.com/football_news.xml'

def parse_rss(raw,now):
    # Standard library parser, bounded input, no external entities/DTD.
    if len(raw)>2_000_000 or re.search(br'<!\s*(DOCTYPE|ENTITY)',raw,re.I):
        raise ValueError('XML no permitido')
    root=ET.fromstring(raw)
    channel=root.find('channel')
    if channel is None: raise ValueError('RSS no reconocido')
    items=[]; urls=set()
    for item in channel.findall('item'):
        title=(item.findtext('title') or '').strip()
        url=(item.findtext('link') or '').strip()
        parsed=urllib.parse.urlparse(url)
        if not title or parsed.scheme not in ('http','https') or parsed.hostname not in ('eyefootball.com','www.eyefootball.com') or parsed.username or parsed.password or url in urls: continue
        try:
            published=parsedate_to_datetime(item.findtext('pubDate') or '')
            if published.tzinfo is None: continue
            published=published.astimezone(UTC)
        except (ValueError,TypeError,OverflowError): continue
        if not now-timedelta(hours=72)<=published<=now: continue
        urls.add(url)
        items.append({'title':title[:300],'url':url,'domain':'Eyefootball','seen':published.isoformat(),'date_type':'publication','source':'Eyefootball RSS'})
    return sorted(items,key=lambda x:x['seen'],reverse=True)

def rss_fetch(now):
    req=urllib.request.Request(RSS_URL,headers={'User-Agent':'SportIQ-context/1.5.3','Accept':'application/rss+xml, application/xml, text/xml'})
    with urllib.request.urlopen(req,timeout=18) as res:
        if urllib.parse.urlparse(res.geturl()).hostname not in ('www.eyefootball.com','eyefootball.com'): raise ValueError('redireccion no reconocida')
        raw=res.read(2_000_001)
    return parse_rss(raw,now)

def rss_reader(fetch=rss_fetch):
    # One request per workflow; all teams share the result. Cache failures too.
    cache=[]
    def get_news(name,now):
        if not cache:
            try: cache.append((fetch(now),None))
            except Exception as exc: cache.append((None,exc))
        items,exc=cache[0]
        if exc is not None: raise exc
        aliases=[a for a in ALIASES.get(name,[name]) if len(norm(a))>=4]
        if not aliases: return {'status':'Eyefootball: nombre ambiguo','items':[]}
        matches=[x for x in items if any(' '+norm(a)+' ' in ' '+norm(x['title'])+' ' for a in aliases)]
        return {'status':'consulta completada','items':matches[:6]}
    return get_news

def news_error(exc):
    # Safe diagnostic: never print raw exception, URL, headers or response body.
    if isinstance(exc,urllib.error.HTTPError):
        code=exc.code
        if code==429: return 'Eyefootball RSS: HTTP 429 (límite de consultas)',True
        if code in (401,403): return f'Eyefootball RSS: HTTP {code} (acceso rechazado)',True
        if code==503: return 'Eyefootball RSS: HTTP 503 (servicio no disponible)',True
        return f'Eyefootball RSS: HTTP {code}',False
    if isinstance(exc,(TimeoutError,socket.timeout)): return 'Eyefootball RSS: tiempo de espera agotado',False
    if isinstance(exc,urllib.error.URLError):
        if isinstance(exc.reason,(TimeoutError,socket.timeout)): return 'Eyefootball RSS: tiempo de espera agotado',False
        return 'Eyefootball RSS: fallo de conexión',False
    if isinstance(exc,json.JSONDecodeError): return 'Eyefootball RSS: respuesta no JSON',False
    if isinstance(exc,(ValueError,ET.ParseError)): return 'Eyefootball RSS: formato no reconocido',False
    return 'Eyefootball RSS: error inesperado ('+type(exc).__name__+')',False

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

def build_context(base,now,key,fetch_pitch=get_pitch,fetch_news=None,delay=time.sleep,clock=utcnow):
    if fetch_news is None: fetch_news=rss_reader()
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
    # All eligible teams use the same feed, without repeated network calls.
    selected=list(teams)  # one shared RSS request, no per-team network budget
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
        if not stopped: delay(0)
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
    print('SportIQ contexto V1.5.3: Eyefootball RSS; GDELT desactivado; alineaciones sin cambios.',flush=True)
    context=build_context(base,now,key);target=ROOT/'site';target.mkdir(exist_ok=True)
    html=(ROOT/'index.html').read_text(encoding='utf-8')
    # Update source and date labels in the deployed copy, not the repository HTML.
    html=html.replace("fuente:'GDELT'", "fuente:'Eyefootball RSS'").replace('Titulares de GDELT de las últimas 72 horas.', 'Titulares de Eyefootball de las últimas 72 horas (RSS).').replace('Fecha de detección, no necesariamente de publicación.', 'Fecha de publicación indicada por la fuente.').replace(' · Detectado ${esc(x.seen)}',' · Publicado ${esc(x.seen)}')
    (target/'index.html').write_text(html,encoding='utf-8')
    (target/'contexto_actual.json').write_text(json.dumps(context,ensure_ascii=False,separators=(',',':')))
    print('Contexto generado. Partidos considerados:',context['status']['fixtures_considered'],'con alineaciones:',len(context['lineups']),'equipos elegibles:',context['status']['news_eligible_teams'],'equipos consultados:',context['status']['news_attempted_teams'],'consultas completadas:',context['status']['news_success_teams'],'titulares:',context['status']['news_items'],flush=True)
if __name__=='__main__': main()
