#!/bin/bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
TMP="$(mktemp -d)"
PORT="${MUSE_BUS_TEST_PORT:-}"
if [[ -z "$PORT" ]]; then
    PORT="$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    print(sock.getsockname()[1])
PY
)"
fi
export MUSE_BUS_TOKEN='local-test-token' MUSE_BUS_DB="$TMP/tasks.sqlite3" MUSE_BUS_HOST=127.0.0.1 MUSE_BUS_PORT="$PORT"
python3 "$ROOT/muse_bus.py" >"$TMP/server.log" 2>&1 &
PID=$!
cleanup() { kill "$PID" 2>/dev/null || true; wait "$PID" 2>/dev/null || true; rm -rf "$TMP"; }
trap cleanup EXIT
python3 - "$PORT" "$PID" "$TMP/server.log" <<'PY'
import json, os, sys, time, urllib.error, urllib.request
base='http://127.0.0.1:'+sys.argv[1]
token='local-test-token'
pid=int(sys.argv[2])
def req(path, method='GET', data=None, auth=True, timeout=2):
    headers={}
    if auth: headers['Authorization']='Bearer '+token
    raw=None
    if data is not None:
        headers['Content-Type']='application/json'; raw=json.dumps(data).encode()
    r=urllib.request.Request(base+path,data=raw,headers=headers,method=method)
    try:
        with urllib.request.urlopen(r,timeout=timeout) as x: return x.status, x.read()
    except urllib.error.HTTPError as e: return e.code,e.read()
def check_server():
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        print(f'ERROR: test server failed to start on port {sys.argv[1]}', file=sys.stderr)
        with open(sys.argv[3]) as log: sys.stderr.write(log.read())
        sys.exit(1)

for _ in range(50):
    try:
        code,body=req('/health',auth=False,timeout=.2)
        if code==200: break
    except Exception:
        pass
    check_server()
    time.sleep(.1)
else: raise AssertionError(f'test server did not start on port {sys.argv[1]}')
assert json.loads(body)=={'ok':True}
assert req('/status',auth=False)[0]==401
code,body=req('/tasks','POST',{'title':'Local task','body':'Run end-to-end','worker':'xiaoer','priority':1})
assert code==201, (code,body)
task=json.loads(body); tid=task['id']; assert task['status']=='pending'
code,body=req('/tasks/next?worker=xiaoer'); assert code==200 and json.loads(body)['id']==tid
code,body=req(f'/tasks/{tid}/claim','POST',{}); assert code==200 and json.loads(body)['status']=='claimed'
code,body=req(f'/tasks/{tid}/deliver','POST',{'result':'done','files':['artifact.txt']}); assert code==200 and json.loads(body)['status']=='delivered'
code,body=req(f'/tasks/{tid}/review','POST',{'verdict':'pass','note':'accepted'}); assert code==200 and json.loads(body)['status']=='reviewed'
code,body=req(f'/tasks/{tid}'); detail=json.loads(body); assert code==200 and detail['result']=='done' and detail['files']==['artifact.txt'] and detail['review_note']=='accepted'
code,body=req('/status'); counts=json.loads(body); assert code==200 and counts=={'pending':0,'claimed':0,'delivered':0,'reviewed':1,'returned':0}, counts
code,body=req('/tasks/next?worker=xiaoer'); assert code==204
print('PASS: health, auth, create, next, claim, deliver, review, detail, status, empty next')
PY
