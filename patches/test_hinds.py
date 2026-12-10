import voix_app as va
import urllib.request, json, time

evs = json.loads(urllib.request.urlopen(urllib.request.Request(
    'http://127.0.0.1:5000/api/events?label=speech&limit=20',
    headers={'x-api-key': va.API_KEY}), timeout=15).read())
evs.sort(key=lambda x: x['start_time'], reverse=True)
print('events speech récents:')
for e in evs[:8]:
    eid = e['id']
    cached = va.os.path.exists(f"media/voix/{eid.replace('/', '_')}.txt")
    print(time.strftime('%d/%m %H:%M', time.localtime(e['start_time'])), eid, 'cache:', cached)

# test du rapprochement hindsight sur les events sans cache
for e in evs[:8]:
    eid = e['id']
    if va.os.path.exists(f"media/voix/{eid.replace('/', '_')}.txt"):
        continue
    fiche, txt = va.hinds_match(e['start_time'])
    print('MATCH', eid, '→', (txt or 'AUCUNE TRANSCRIPTION DANS LA FICHE')[:90])
    print('   fiche:', (fiche or 'aucune')[:110])
