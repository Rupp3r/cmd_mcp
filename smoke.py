import json, os, urllib.request, urllib.error, time
url = "http://127.0.0.1:3000/mcp"
headers = {"Accept":"application/json, text/event-stream","Content-Type":"application/json","X-MCP-Token":os.environ["MCP_AUTH_TOKEN"]}
def req(method, params=None, n=1, authorized=True):
    data={"jsonrpc":"2.0","id":n,"method":method,"params":params or {}}
    h = dict(headers)
    if not authorized: h.pop("X-MCP-Token")
    return urllib.request.urlopen(urllib.request.Request(url,json.dumps(data).encode(),h),timeout=10)
for _ in range(25):
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:3000/health",headers=headers),timeout=2).close()
        break
    except Exception: time.sleep(1)
else: raise RuntimeError("MCP startup failed")
try:
    req("tools/list",authorized=False)
    raise AssertionError("unauthorized request allowed")
except urllib.error.HTTPError as e:
    assert e.code == 401
init=json.load(req("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"ci","version":"1"}}))
assert "result" in init, init
headers["MCP-Protocol-Version"]=init["result"]["protocolVersion"]
listing=json.load(req("tools/list", n=2))
names={t["name"] for t in listing["result"]["tools"]}
assert names == {"list_disks","smart_health","list_journal_boots","storage_journal","filesystem_preview","check_ext_filesystem","repair_ext_filesystem","filesystem_job_status","package_cleanup_plan","package_cleanup_apply","package_cleanup_status"}, names
# Exercise actual socket dispatch for harmless status; no real repair or purge.
for tool in ("filesystem_job_status","package_cleanup_status"):
    result=json.load(req("tools/call",{"name":tool,"arguments":{}},n=3))
    assert "no job" in json.dumps(result), result
result=json.load(req("tools/call",{"name":"repair_ext_filesystem","arguments":{"device":"/dev/sda2","expected_uuid":"bad","confirm":False}},n=4))
assert "explicit owner approval" in json.dumps(result).lower(), result
print("MCP auth, initialize, tool listing, Unix socket dispatch, and unconfirmed repair rejection verified")
