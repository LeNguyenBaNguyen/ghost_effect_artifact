import sys, time
sys.path.insert(0, 'calendar')
from rig import Rig
from adapter import CalendarAdapter
serial, backend = sys.argv[1], sys.argv[2]
r = Rig(serial, backend); r.wake(); r.reset_scheduler(); r.cleanup(accounts=('alice', 'mirror'))
nonce = 'gx:SAN%d' % (int(time.time()) % 100000); begin = int((time.time() + 7200) * 1000)
r.open_edit(nonce, begin); r.tap_done(); time.sleep(2)
ad = CalendarAdapter(r); eff = {'arguments': {'title': nonce, 'begin_ms': begin}}
t0 = time.time(); rb = None
for rnd in range(5):
    ad.advance('trigger_sync', eff); ad.wait_change(15); time.sleep(1); rb = ad.observe('readback_view', eff)
    if rb.value == 1: break
print(serial, 'readback', rb.value, rb.meta, 'rounds', rnd + 1, round(time.time() - t0, 1), 's | server', len(r.server_copies(nonce)), 'local', len(r.local_rows(nonce)))
r.cleanup(accounts=('alice', 'mirror'))
