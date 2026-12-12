#!/bin/sh
set -eu

here=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
temp_parent=$(CDPATH= cd "${TMPDIR:-/tmp}" && pwd -P)
temp=$(mktemp -d "$temp_parent/kas-station-check.XXXXXX")
temp=$(CDPATH= cd "$temp" && pwd -P)
case "$temp" in "$temp_parent"/kas-station-check.??????) ;; *) exit 1;; esac
trap 'rm -rf "$temp"' 0
trap 'exit 1' HUP INT TERM

station="$temp/fake station"
voice="$station/data/opt/alisa-standalone"
router="$station/data/opt/kas-command-router"
runtime="$station/run/kas-command-router"
proc="$station/proc"
mkdir -p "$voice/bin" "$voice/state" "$router" "$runtime" "$station/etc/init.d" \
    "$proc/sys/kernel/random" "$proc/4242" "$temp/bin"

cat > "$voice/bin/alisa-standalone" <<'SH'
#!/bin/sh
[ "$#" -eq 2 ] && [ "$1" = status ] &&
    [ "$2" = "$KAS_ROOT/data/opt/alisa-standalone/state" ] || exit 2
cat "$2/status.json"
SH
cat > "$temp/bin/date" <<'SH'
#!/bin/sh
[ "$*" = '+%s' ] || exit 2
printf '%s\n' 1700000000
SH
chmod +x "$voice/bin/alisa-standalone" "$temp/bin/date"
export PATH="$temp/bin:$PATH"

cat > "$voice/state/status.json" <<'JSON'
{
  "settings": {"phase": "decoy", "agent_connected": false, "title": "[a, \"b\"]"},
  "features": ["another_feature", "prepare_chats_v\u0031"],
  "phase": "idle",
  "agent_connected": true
}
JSON
cat > "$temp/routes.json" <<'JSON'
{
  "version": 1,
  "project_sessions": true,
  "routes": [
    {"phrase":"\u043a\u0443\u0445\u043d\u044f","chat_id":"00000000-0000-4000-8000-000000000001","project_id":"g-p-kitchen","conversation_id":""},
    {"phrase":"\u0441\u0435\u0442\u044c","chat_id":"00000000-0000-4000-8000-000000000002","project_id":"g-p-network","conversation_id":""}
  ],
  "catalog": [
    {"chat_id":"00000000-0000-4000-8000-000000000001","project_id":"g-p-kitchen","project_session":true},
    {"chat_id":"00000000-0000-4000-8000-000000000002","project_id":"g-p-network","project_session":true}
  ]
}
JSON
cp "$temp/routes.json" "$router/routes.json"
printf '%s\n' '{"ready":true,"updated_unix":1699999881,"worker_pid":4242}' > "$runtime/status.json"
printf '%s\n' '{"target_per_project":8,"loaded_empty":{"g-p-kitchen":8,"g-p-network":10}}' > "$runtime/project-pool.json"
printf '%s\n' '4242 (router) S 1' > "$proc/4242/stat"
printf '%s\n' 'e62a7955-9628-4e31-b451-ae698751f630' > "$proc/sys/kernel/random/boot_id"
printf '%s\n' '1752.25 4200.00' > "$proc/uptime"
printf '%s\n' 'MemFree: 4096 kB' 'MemAvailable: 81920 kB' > "$proc/meminfo"
touch "$station/etc/init.d/S99zkasroutes" "$station/etc/resolv.conf.head"

run_check() {
    if ! KAS_ROOT="$station" "${TEST_SHELL:-sh}" -s < "$here/station_check.sh" > "$temp/$1.json"; then
        printf 'FAIL %s: station_check.sh did not produce a report\n' "$1" >&2
        exit 1
    fi
}

run_check healthy
rm "$router/routes.json"
run_check missing_routes
cp "$temp/routes.json" "$router/routes.json"

touch "$router/pending.json"
printf '%s\n' '{"target_per_project":8,"loaded_empty":{}}' > "$runtime/project-pool.json"
run_check partial
rm "$router/pending.json"

printf '%s\n' '{"ready":true,"updated_unix":1699999880,"worker_pid":4242}' > "$runtime/status.json"
printf '%s\n' '4242 (router) Z 1' > "$proc/4242/stat"
rm "$station/etc/resolv.conf.head"
run_check stale_and_zombie

printf '%s\n' '{"ready":false,"updated_unix":1700000000,"worker_pid":4242}' > "$runtime/status.json"
printf '%s\n' '4242 (router) S 1' > "$proc/4242/stat"
printf '%s\n' '{"phase":"active","agent_connected":false,"features":["other"]}' > "$voice/state/status.json"
printf '%s\n' 'MemFree: 4096 kB' > "$proc/meminfo"
printf '%s\n' '{"version":1,"project_sessions":true,"routes":[],}' > "$router/routes.json"
run_check invalid_routes_and_disconnected

"${PYTHON:-python3}" - "$temp" <<'PY'
import json
import sys
from pathlib import Path

directory = Path(sys.argv[1])
names = {
    "voice", "prepare_chats_v1", "routes", "router_status", "project_pool",
    "router_process", "init_hook", "pending", "dns", "boot_id", "uptime", "memory",
}


def report(case, overall, **statuses):
    lines = (directory / f"{case}.json").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1, (case, "expected exactly one JSON line")
    data = json.loads(lines[0])
    assert data["overall"] == overall, (case, data)
    checks = data["checks"]
    assert len(checks) == len(names), (case, checks)
    assert {check["name"] for check in checks} == names, (case, checks)
    for check in checks:
        assert check["status"] == statuses.get(check["name"], "ok"), (case, check)
        assert isinstance(check["detail"], dict), (case, check)
    return {check["name"]: check["detail"] for check in checks}


healthy = report("healthy", "ok")
assert healthy["voice"] == {"phase": "idle", "agent_connected": True}
assert healthy["prepare_chats_v1"] == {"supported": True}
assert healthy["routes"] == {"project_sessions": True, "projects": 2}
assert healthy["router_status"] == {"ready": True, "age_s": 119}
assert healthy["project_pool"] == {
    "target_per_project": 8,
    "projects": {
        "g-p-kitchen": {"loaded_empty": 8, "deficit": 0},
        "g-p-network": {"loaded_empty": 10, "deficit": 0},
    },
}
assert healthy["router_process"]["pid"] == 4242
assert healthy["boot_id"]["id"] == "e62a7955-9628-4e31-b451-ae698751f630"
assert healthy["uptime"]["seconds"] == 1752.25
assert healthy["memory"] == {"kib": 81920, "source": "MemAvailable"}
print("PASS healthy (overall=ok)")

report("missing_routes", "fail", routes="fail", project_pool="warn")
print("PASS missing routes.json (overall=fail)")

partial = report("partial", "warn", project_pool="warn", pending="warn")
assert partial["project_pool"]["projects"] == {
    project: {"loaded_empty": 0, "deficit": 8} for project in ("g-p-kitchen", "g-p-network")
}
print("PASS pending.json and empty pool (overall=warn)")

stale = report("stale_and_zombie", "fail", router_status="fail", project_pool="warn",
               router_process="fail", dns="warn")
assert stale["router_status"] == {"ready": True, "age_s": 120}
print("PASS 120s status, zombie router and missing DNS head (overall=fail)")

invalid = report("invalid_routes_and_disconnected", "fail", routes="fail", voice="fail",
                 prepare_chats_v1="warn", router_status="fail", project_pool="warn", dns="warn",
                 memory="warn")
assert invalid["router_status"] == {"ready": False, "age_s": 0}
assert invalid["voice"] == {"phase": "active", "agent_connected": False}
assert invalid["memory"] == {"kib": 4096, "source": "MemFree"}
print("PASS invalid routes JSON, disconnected voice and unready router (overall=fail)")
print((directory / "healthy.json").read_text(encoding="utf-8").strip())
PY
