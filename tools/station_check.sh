#!/bin/sh

root=${KAS_ROOT:-}
root=${root%/}
voice="$root/data/opt/alisa-standalone"
router="$root/data/opt/kas-command-router"

voice_json=
voice_error=
if [ ! -f "$voice/bin/alisa-standalone" ] || [ ! -x "$voice/bin/alisa-standalone" ]; then
    voice_error="alisa-standalone missing or not executable"
elif ! voice_json=$("$voice/bin/alisa-standalone" status "$voice/state" </dev/null 2>/dev/null); then
    voice_error="alisa-standalone status failed"
fi

# Read the worker state independently of the last published router status.
router_pid=
for stat_file in "$root"/proc/[1-9]*/stat; do
    [ -r "$stat_file" ] || continue
    pid=${stat_file%/stat}
    pid=${pid##*/}
    case "$pid" in *[!0-9]*) continue;; esac
    IFS= read -r stat_line 2>/dev/null < "$stat_file" || continue
    case "$stat_line" in
        "$pid (router) "[RSDTtIWKP]" "*) router_pid=$pid; break;;
    esac
done

hook=false
pending=false
dns=false
[ ! -f "$root/etc/init.d/S99zkasroutes" ] || hook=true
[ ! -e "$router/pending.json" ] && [ ! -L "$router/pending.json" ] || pending=true
[ ! -f "$root/etc/resolv.conf.head" ] || dns=true

# Parse JSON with POSIX awk so the Station needs only its existing shell and applets.
printf '%s\n' "$voice_json" | KAS_ROOT="$root" LC_ALL=C awk \
    -v voice_error="$voice_error" -v router_pid="$router_pid" \
    -v hook="$hook" -v pending="$pending" -v dns="$dns" '
function read_text(path,    line, result, rc) {
    while ((rc = (getline line < path)) > 0) result = result line "\n"
    close(path)
    return rc < 0 ? "" : result
}

function next_token(    ch, rest) {
    while ((ch = substr(source, offset, 1)) ~ /[ \t\r\n]/) offset++
    if (ch == "") return ""
    if (index("{}[],:", ch)) {
        offset++
        return ch
    }
    rest = substr(source, offset)
    if (match(rest, /^(true|false|null|-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?)/) ||
        match(rest, /^"([^"\\[:cntrl:]]|\177|\\(["\\\/bfnrt]|u[[:xdigit:]][[:xdigit:]][[:xdigit:]][[:xdigit:]]))*"/)) {
        offset += RLENGTH
        return substr(rest, 1, RLENGTH)
    }
    return "invalid"
}

# Normalize escaped ASCII names for the fields, features and project IDs we inspect.
function json_name(raw,    text, name, ch, hex, code, i, j) {
    if (raw !~ /^"/) return ""
    text = substr(raw, 2, length(raw) - 2)
    if (index(text, "\\") == 0) return text
    for (i = 1; i <= length(text); i++) {
        ch = substr(text, i, 1)
        if (ch == "\\") {
            ch = substr(text, ++i, 1)
            if (ch == "u") {
                hex = tolower(substr(text, i + 1, 4))
                code = 0
                for (j = 1; j <= 4; j++)
                    code = 16 * code + index("0123456789abcdef", substr(hex, j, 1)) - 1
                if (code < 32 || code > 126) return raw
                ch = sprintf("%c", code)
                i += 4
            } else if (index("\"\\/", ch) == 0) {
                return raw
            }
        }
        name = name ch
    }
    return name
}

function parse_value(tok, depth,    id, end, key, value_id) {
    if (depth > 64 || tok == "" || tok == "invalid" || index("]}:,", tok)) return 0
    id = ++nodes
    if (tok != "{" && tok != "[") {
        scalar[id] = tok
        return id
    }
    shape[id] = tok
    end = tok == "{" ? "}" : "]"
    tok = next_token()
    if (tok == end) return id
    for (;;) {
        if (end == "}") {
            if (tok !~ /^"/ || next_token() != ":") return 0
            key = json_name(tok)
            tok = next_token()
        } else {
            key = ++items[id]
        }
        value_id = parse_value(tok, depth + 1)
        if (!value_id) return 0
        child[id, key] = value_id
        tok = next_token()
        if (tok == end) return id
        if (tok != ",") return 0
        tok = next_token()
    }
}

function parse_object(document,    id) {
    split("", scalar)
    split("", shape)
    split("", items)
    split("", child)
    source = document
    offset = 1
    nodes = 0
    id = parse_value(next_token(), 0)
    return id && shape[id] == "{" && next_token() == "" ? id : 0
}

function uint(value) {
    return length(value) <= 19 && value ~ /^(0|[1-9][0-9]*)$/
}

function check(name, status, detail) {
    if (checks != "") checks = checks ","
    checks = checks "{\"name\":\"" name "\",\"status\":\"" status "\",\"detail\":" detail "}"
    if (status == "fail" || (status == "warn" && overall == "ok")) overall = status
}

function problem(name, status, message) {
    check(name, status, "{\"error\":\"" message "\"}")
}

function check_voice(document,    id, phase, connected, features, supported, i) {
    id = voice_error == "" ? parse_object(document) : 0
    if (!id) {
        problem("voice", "fail", voice_error != "" ? voice_error : "invalid native status JSON")
        problem("prepare_chats_v1", "warn", "native status unavailable")
        return
    }
    phase = scalar[child[id, "phase"]]
    connected = scalar[child[id, "agent_connected"]]
    if (phase ~ /^"[ -~]+"$/ && connected ~ /^(true|false)$/) {
        check("voice", connected == "true" ? "ok" : "fail",
              "{\"phase\":" phase ",\"agent_connected\":" connected "}")
    } else {
        problem("voice", "fail", "missing or invalid phase or agent_connected")
    }

    features = child[id, "features"]
    supported = "false"
    for (i = 1; i <= items[features]; i++) {
        if (json_name(scalar[child[features, i]]) == "prepare_chats_v1") supported = "true"
    }
    check("prepare_chats_v1", supported == "true" ? "ok" : "warn", "{\"supported\":" supported "}")
}

function check_routes(path,    id, routes, mode, route, project, i, seen) {
    id = parse_object(read_text(path))
    routes = child[id, "routes"]
    mode = child[id, "project_sessions"]
    project_mode = mode ? scalar[mode] : "false"
    if (!id || scalar[child[id, "version"]] !~ /^1$/ || shape[routes] != "[" ||
        project_mode !~ /^(true|false)$/ || items[routes] > 64 ||
        (project_mode == "true" && !items[routes])) {
        problem("routes", "fail", "missing or invalid routes.json")
        return
    }
    for (i = 1; i <= items[routes]; i++) {
        route = child[routes, i]
        project = json_name(scalar[child[route, "project_id"]])
        if (shape[route] != "{" || project !~ /^g-p-[A-Za-z0-9_-]+$/ || length(project) > 128) {
            problem("routes", "fail", "invalid project_id in routes.json")
            return
        }
        if (!(project in seen)) {
            seen[project] = 1
            projects[++project_count] = project
        }
    }
    routes_valid = 1
    check("routes", project_mode == "true" ? "ok" : "warn",
          "{\"project_sessions\":" project_mode ",\"projects\":" (project_count + 0) "}")
}

function check_router_status(path,    id, ready, updated, cmd, rc, now, age) {
    id = parse_object(read_text(path))
    ready = scalar[child[id, "ready"]]
    updated = scalar[child[id, "updated_unix"]]
    if (!id || ready !~ /^(true|false)$/ || !uint(updated)) {
        problem("router_status", "fail", "missing or invalid status.json")
        return
    }
    cmd = "date +%s"
    rc = (cmd | getline now)
    close(cmd)
    if (rc != 1 || !uint(now)) {
        problem("router_status", "fail", "station clock unavailable")
        return
    }
    age = now - updated
    check("router_status", ready == "true" && age >= 0 && age < 120 ? "ok" : "fail",
          "{\"ready\":" ready ",\"age_s\":" sprintf("%.0f", age) "}")
}

function check_pool(path,    id, counts, project, target, i, entry, loaded, missing, status, details) {
    if (!routes_valid || project_mode != "true") {
        problem("project_pool", "warn", routes_valid ? "project mode disabled" : "routes unavailable")
        return
    }
    id = parse_object(read_text(path))
    counts = child[id, "loaded_empty"]
    if (!id || (counts && shape[counts] != "{")) {
        problem("project_pool", "warn", "missing or invalid project-pool.json")
        return
    }
    target = 8
    status = "ok"
    for (i = 1; i <= project_count; i++) {
        project = projects[i]
        entry = child[counts, project]
        loaded = entry ? scalar[entry] : 0
        if (!uint(loaded)) {
            problem("project_pool", "warn", "invalid loaded_empty count")
            return
        }
        missing = target - loaded
        if (missing < 0) missing = 0
        if (missing > 0) status = "warn"
        if (i > 1) details = details ","
        details = details "\"" project "\":{\"loaded_empty\":" loaded ",\"deficit\":" missing "}"
    }
    check("project_pool", status, "{\"target_per_project\":" target ",\"projects\":{" details "}}")
}

function check_system(proc,    id, path, line, fields, available, free, source) {
    id = read_text(proc "/sys/kernel/random/boot_id")
    sub(/\n$/, "", id)
    if (length(id) == 36 && id ~ /^[[:xdigit:]]+-[[:xdigit:]]+-[[:xdigit:]]+-[[:xdigit:]]+-[[:xdigit:]]+$/)
        check("boot_id", "ok", "{\"id\":\"" id "\"}")
    else
        problem("boot_id", "warn", "boot_id unavailable")

    split(read_text(proc "/uptime"), fields, " ")
    if (fields[1] ~ /^(0|[1-9][0-9]*)(\.[0-9]+)?$/)
        check("uptime", "ok", "{\"seconds\":" fields[1] "}")
    else
        problem("uptime", "warn", "uptime unavailable")

    path = proc "/meminfo"
    while ((getline line < path) > 0) {
        split(line, fields, " ")
        if (fields[3] != "kB") continue
        if (fields[1] == "MemAvailable:") available = fields[2]
        if (fields[1] == "MemFree:") free = fields[2]
    }
    close(path)
    source = uint(available) ? "MemAvailable" : "MemFree"
    if (source == "MemFree") available = free
    # Below ~32 MiB the native client and router start competing with the kernel cache.
    if (uint(available))
        check("memory", available >= 32768 ? "ok" : "warn", "{\"kib\":" available ",\"source\":\"" source "\"}")
    else
        problem("memory", "warn", "free memory unavailable")
}

{ voice_document = voice_document $0 "\n" }

END {
    overall = "ok"
    root = ENVIRON["KAS_ROOT"]
    router = root "/data/opt/kas-command-router"
    runtime = root "/run/kas-command-router"
    check_voice(voice_document)
    check_routes(router "/routes.json")
    check_router_status(runtime "/status.json")
    check_pool(runtime "/project-pool.json")

    if (router_pid != "")
        check("router_process", "ok", "{\"pid\":" router_pid "}")
    else
        problem("router_process", "fail", "router worker not running")
    check("init_hook", hook == "true" ? "ok" : "fail", "{\"present\":" hook "}")
    check("pending", pending == "true" ? "warn" : "ok", "{\"present\":" pending "}")
    check("dns", dns == "true" ? "ok" : "warn", "{\"present\":" dns "}")
    check_system(root "/proc")
    print "{\"overall\":\"" overall "\",\"checks\":[" checks "]}"
}'
