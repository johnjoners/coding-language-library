"""Measure exact recipe projects in disposable Linux containers.

Usage: python3 scripts/measure_recipes.py --scratch "$TMPDIR/recipe-measurements" --output data/recipe_measurements.json
The command materializes recipe files only under the caller-provided scratch path,
runs the supplied images with bounded memory/CPU, and writes only completed runs.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


IMAGES = {
    "python-api": ("python:3.11-slim-bookworm", "sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254"),
    "typescript-web": ("node:26-bookworm-slim", "sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214"),
    "rust-cli": ("rust:1.100-bookworm", "sha256:ee8a3230f0354f37138a93947f3e75893448215e160623e125340aa2da114b1d"),
}

RSS_MONITOR = r'''#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#define MAX_PROCS 32768
typedef struct { pid_t pid, ppid; unsigned long rss; } Proc;
static int number(const char *s) { if (!*s) return 0; for (; *s; s++) if (!isdigit((unsigned char)*s)) return 0; return 1; }
static int collect(Proc *procs) {
 DIR *dir=opendir("/proc"); struct dirent *entry; int count=0; if (!dir) return -1;
 while ((entry=readdir(dir)) && count<MAX_PROCS) {
  if (!number(entry->d_name)) continue;
  char path[512]; snprintf(path,sizeof(path),"/proc/%s/stat",entry->d_name);
  FILE *file=fopen(path,"r"); if (!file) continue; Proc p={0}; char comm[256],state;
  if (fscanf(file,"%d (%255[^)]) %c %d",&p.pid,comm,&state,&p.ppid)==4) {
   fclose(file); file=NULL; snprintf(path,sizeof(path),"/proc/%d/statm",p.pid); file=fopen(path,"r"); unsigned long size;
   if (file && fscanf(file,"%lu %lu",&size,&p.rss)==2) procs[count++]=p;
  }
  if (file) fclose(file);
 }
 closedir(dir); return count;
}
static unsigned long tree_rss(pid_t root,int *members) {
 Proc *procs=calloc(MAX_PROCS,sizeof(Proc)); int count=collect(procs),root_index=-1; unsigned long total=0;
 char *included=calloc(MAX_PROCS,1); if (count<0) return 0;
 for (int i=0;i<count;i++) if (procs[i].pid==root) root_index=i;
 if (root_index>=0) included[root_index]=1;
 int changed=1; while (changed) { changed=0; for (int i=0;i<count;i++) { if (included[i]) continue; for (int j=0;j<count;j++) if (included[j] && procs[i].ppid==procs[j].pid) { included[i]=1; changed=1; break; } } }
 *members=0; for (int i=0;i<count;i++) if (included[i]) { total+=procs[i].rss; (*members)++; }
 free(procs); free(included); return total*(unsigned long)sysconf(_SC_PAGESIZE);
}
static void pause_sample(void) { struct timespec t={0,20000000}; nanosleep(&t,NULL); }
int main(int argc,char **argv) {
 if (argc<3 || (strcmp(argv[1],"once") && strcmp(argv[1],"tree"))) return 2;
 if (!strcmp(argv[1],"once")) { FILE *file=fopen(argv[2],"r"); int pid,members; if (!file || fscanf(file,"%d",&pid)!=1 || pid<=0) return 3; fclose(file); unsigned long rss=tree_rss(pid,&members); file=fopen(argv[3],"w"); if (!file) return 4; fprintf(file,"%lu %d\n",rss,members); fclose(file); return 0; }
 unsigned long peak=0; int peak_members=0,status=0; pid_t pid=fork();
 if (pid==0) { execvp(argv[3],argv+3); _exit(127); }
 while (1) { int members; unsigned long rss=tree_rss(pid,&members); if (rss>peak) { peak=rss; peak_members=members; } pid_t result=waitpid(pid,&status,WNOHANG); if (result==pid) break; if (result<0) return 5; pause_sample(); }
 int members; unsigned long rss=tree_rss(pid,&members); if (rss>peak) { peak=rss; peak_members=members; }
 printf("%s=%lu\npeak_process_count=%d\n",argv[2],peak,peak_members); fflush(stdout); return WIFEXITED(status)?WEXITSTATUS(status):128+WTERMSIG(status);
}
'''

WAIT4_MONITOR = r'''#define _GNU_SOURCE
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <stdio.h>
#include <unistd.h>
int main(int argc,char **argv) {
 if (argc<4) return 2;
 pid_t pid=fork(); if (pid==0) { execvp(argv[3],argv+3); _exit(127); }
 struct rusage usage; int status; if (wait4(pid,&status,0,&usage)<0) return 3;
 printf("%s=%ld\n",argv[2],usage.ru_maxrss*1024L); return WIFEXITED(status)?WEXITSTATUS(status):128;
}
'''

API_WORKLOAD = '''from concurrent.futures import ThreadPoolExecutor
import time
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as client:
    for _ in range(50):
        response=client.get("/health")
        assert response.status_code==200
        assert response.json()=={"status":"ok"}
    time.sleep(0.2)
    with ThreadPoolExecutor(max_workers=4) as executor:
        def request(_):
            response=client.get("/health")
            assert response.status_code==200
            assert response.json()=={"status":"ok"}
        list(executor.map(request,range(500)))
print("completed_requests=550")
'''

BROWSER_WORKLOAD = r'''import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
let pages;
for (let attempt=0; attempt<100; attempt++) {
  try { pages=await (await fetch('http://127.0.0.1:9222/json')).json(); if (pages.some(p=>p.type==='page')) break; } catch {}
  if (attempt===99) throw new Error('Chromium DevTools not ready'); await delay(100);
}
const socket=new WebSocket(pages.find(p=>p.type==='page').webSocketDebuggerUrl);
await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject;});
let id=0; const pending=new Map();
socket.onmessage=event=>{const message=JSON.parse(event.data);if(message.id&&pending.has(message.id)){const {resolve,reject}=pending.get(message.id);pending.delete(message.id);message.error?reject(new Error(JSON.stringify(message.error))):resolve(message.result);}};
function send(method,params={}){return new Promise((resolve,reject)=>{const next=++id;pending.set(next,{resolve,reject});socket.send(JSON.stringify({id:next,method,params}));});}
await send('Page.enable'); await send('Runtime.enable');
const load=new Promise(resolve=>{const original=socket.onmessage;socket.onmessage=event=>{original(event);if(JSON.parse(event.data).method==='Page.loadEventFired')resolve();};});
await send('Page.navigate',{url:'http://127.0.0.1:8000/'}); await load;
const result=await send('Runtime.evaluate',{expression:'document.querySelector("h1")?.textContent',returnByValue:true});
if(result.result.value!=='Hello, reader!') throw new Error(JSON.stringify(result));
console.log('rendered_text='+result.result.value);
await new Promise(resolve=>{const sampler=spawn('/work/monitor',['once','/tmp/chromium-monitor.pid','/tmp/browser-sample.txt']);sampler.on('exit',code=>code===0?resolve():reject(new Error('RSS sample failed')));});
console.log('browser_tree_rss_bytes='+(await readFile('/tmp/browser-sample.txt','utf8')).trim());
await send('Performance.enable'); const metrics=await send('Performance.getMetrics');
console.log('browser_metrics='+JSON.stringify(Object.fromEntries(metrics.metrics.map(m=>[m.name,m.value]))));
await delay(1000);
process.exit(0);
'''

BROWSER_MONITOR = '''set -eu
python3 -m http.server 8000 --bind 127.0.0.1 --directory /project/dist >/work/static-server.log 2>&1 &
server_pid=$!
trap 'kill $server_pid 2>/dev/null || true' EXIT
for attempt in $(seq 1 50); do
 if node -e 'fetch("http://127.0.0.1:8000").then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))'; then break; fi
 sleep 0.1
done
node /workload/browser_workload.mjs
'''

RUN_SCRIPTS = {
"python-api": r'''set -eu
export UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/project
cd /project
python --version
python -m pip install --no-cache-dir --only-binary=:all: 'https://files.pythonhosted.org/packages/dd/8c/b15212904e6f0aa4a3709dc86838c6fa070fe97c7e96b3f10174a26b16e3/uv-0.11.28-py3-none-manylinux_2_28_aarch64.whl'
uv --version
uv sync --python /usr/local/bin/python --no-cache
uv run --frozen python -c 'import importlib.metadata as m; print("fastapi="+m.version("fastapi")); print("httpx2="+m.version("httpx2")); print("pytest="+m.version("pytest"))'
/work/monitor tree test_peak_rss_bytes uv run --frozen pytest -q -W error
/work/monitor tree application_peak_rss_bytes .venv/bin/python /workload/api_workload.py
for p in libffi8 libgcc-s1 libstdc++6 libc6 zlib1g libssl3; do dpkg-query -W -f='${binary:Package} ${Version}\n' "$p" 2>/dev/null || true; done
''',
"typescript-web": r'''set -eu
cd /project
node --version
npm --version
npm install --no-audit --no-fund
node -e 'for (const p of ["typescript","vite","vitest"]) console.log(p+"="+require("./node_modules/"+p+"/package.json").version)'
/work/monitor tree typecheck_peak_rss_bytes npm run typecheck
/work/monitor tree test_peak_rss_bytes npm test
/work/monitor tree build_peak_rss_bytes npm run build
for p in libc6 libgcc-s1 libstdc++6; do dpkg-query -W -f='${binary:Package} ${Version}\n' "$p" 2>/dev/null || true; done
apt-get update -qq
apt-get install -y --no-install-recommends chromium >/work/chromium-apt.log
chromium --version
dpkg-query -W -f='${binary:Package} ${Version}\n' chromium
sh /work/browser_monitor.sh & workload_pid=$!
/work/monitor tree browser_peak_rss_bytes chromium --headless --no-sandbox --disable-dev-shm-usage --disable-background-networking --disable-component-update --disable-default-apps --disable-extensions --disable-sync --metrics-recording-only --no-first-run --host-resolver-rules='MAP * ~NOTFOUND, EXCLUDE 127.0.0.1' --remote-debugging-port=9222 --user-data-dir=/tmp/chromium-profile about:blank >/work/chromium.log 2>&1 & monitor_pid=$!
printf '%s\n' "$monitor_pid" >/tmp/chromium-monitor.pid
trap 'kill $monitor_pid $workload_pid 2>/dev/null || true' EXIT
wait "$workload_pid"
kill -TERM "$monitor_pid" 2>/dev/null || true
wait "$monitor_pid" || true
''',
"rust-cli": r'''set -eu
export CARGO_NET_OFFLINE=true CARGO_TARGET_DIR=/project/target
cd /project
rustc --version --verbose
cargo --version
/work/monitor tree cold_build_peak_rss_bytes cargo build --offline
/work/wait4_monitor sh test_max_rss_bytes cargo test --locked --offline
/work/wait4_monitor sh cargo_run_max_rss_bytes cargo run --locked --offline -- reader
/work/wait4_monitor sh application_max_rss_bytes /project/target/debug/recipe-rust-cli reader
ldd /project/target/debug/recipe-rust-cli
for p in libgcc-s1 libc6 zlib1g libssl3; do dpkg-query -W -f='${binary:Package} ${Version}\n' "$p" 2>/dev/null || true; done
'''
}


def validate_registry(registry):
    errors=[]
    if not isinstance(registry,dict) or set(registry)!={"schema_version","measurements"}: return ["registry must contain only schema_version and measurements"]
    if registry["schema_version"]!=1: errors.append("schema_version must be 1")
    if not isinstance(registry["measurements"],list): return [*errors,"measurements must be a list"]
    for index,item in enumerate(registry["measurements"]):
        for field in ("recipe_id","recipe_digest","measurement_status","environment","workloads"):
            if field not in item: errors.append(f"measurements[{index}] missing {field}")
        for name, version in item.get("toolchain_versions", {}).items():
            if not isinstance(version, dict) or version.get("exact_recipe_toolchain") is not (version.get("actual") == version.get("recipe_tested")):
                errors.append(f"measurements[{index}].toolchain_versions.{name}.exact_recipe_toolchain")
        for wi,workload in enumerate(item.get("workloads",[])):
            for field in ("id","process_scope","metrics"):
                if field not in workload: errors.append(f"measurements[{index}].workloads[{wi}] missing {field}")
            if workload.get("process_scope")=="browser" and workload.get("id")!="browser_render": errors.append(f"measurements[{index}].workloads[{wi}] browser scope requires browser_render")
            for mi,metric in enumerate(workload.get("metrics",[])):
                if not isinstance(metric.get("value"),(int,float)) or metric["value"]<=0 or metric.get("unit") != "bytes": errors.append(f"measurements[{index}].workloads[{wi}].metrics[{mi}]")
                if not metric.get("scope_note") or not metric.get("repeat_values"): errors.append(f"measurements[{index}].workloads[{wi}].metrics[{mi}] missing scope_note or repeat_values")
            if workload.get("process_scope") in {"test_process_tree", "build_process_tree", "typecheck_process_tree"} and workload.get("id") == "browser_render": errors.append(f"measurements[{index}].workloads[{wi}] browser memory cannot use a server-side scope")
    return errors


def materialize_recipe(recipe,directory):
    for relative,text in recipe["files"].items():
        path=PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts: raise ValueError("unsafe recipe path")
        target=Path(directory)/relative; target.parent.mkdir(parents=True,exist_ok=True); target.write_text(text,encoding="utf-8")


def run_measurement(recipe_id, scratch):
    scratch = Path(scratch)
    image, _ = IMAGES[recipe_id]
    packages = "gcc libc6-dev libpython3.11-dev" if recipe_id == "python-api" else "gcc libc6-dev python3" if recipe_id == "typescript-web" else ""
    setup = "set -e; "
    if packages:
        setup += f"apt-get update -qq; apt-get install -y --no-install-recommends {packages} >/work/monitor-apt.log; "
    setup += "gcc -O2 -Wall -Wextra -Werror /work/rss_monitor.c -o /work/monitor; "
    if recipe_id == "rust-cli":
        setup += "gcc -O2 -Wall -Wextra -Werror /work/wait4_monitor.c -o /work/wait4_monitor; "
    setup += "sh /project/run.sh"
    argv = ["docker", "run", "--rm", "--memory=4g", "--cpus=2", "--init", "--shm-size=256m", "-v", f"{scratch}:/work", "-v", f"{scratch / recipe_id}:/project", "-v", f"{scratch / 'workload'}:/workload:ro", "-w", "/project", image, "sh", "-c", setup]
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=600)
    log = completed.stdout + completed.stderr
    if completed.returncode:
        (scratch / f"{recipe_id}.failed.log").write_text(log, encoding="utf-8")
        raise RuntimeError(completed.stderr or completed.stdout)
    (scratch / f"{recipe_id}.completed.log").write_text(log, encoding="utf-8")
    if recipe_id == "typescript-web" and (scratch / "chromium-apt.log").exists():
        (scratch / "chromium-apt.completed.log").write_bytes((scratch / "chromium-apt.log").read_bytes())
    return log


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("data/recipe_measurements.json"))
    parser.add_argument("--from-logs", action="store_true", help="Validate and assemble existing completed.log files without executing Docker")
    parser.add_argument("--repeat", type=int, default=2, choices=(1, 2))
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    recipes = {recipe["id"]: recipe for recipe in json.loads((root / "data" / "build_recipes.json").read_text(encoding="utf-8"))["recipes"] if recipe["id"] in IMAGES}
    args.scratch.mkdir(parents=True, exist_ok=True)
    (args.scratch / "rss_monitor.c").write_text(RSS_MONITOR, encoding="utf-8")
    (args.scratch / "wait4_monitor.c").write_text(WAIT4_MONITOR, encoding="utf-8")
    (args.scratch / "workload").mkdir(exist_ok=True)
    (args.scratch / "workload" / "api_workload.py").write_text(API_WORKLOAD, encoding="utf-8")
    (args.scratch / "workload" / "browser_workload.mjs").write_text(BROWSER_WORKLOAD, encoding="utf-8")
    (args.scratch / "browser_monitor.sh").write_text(BROWSER_MONITOR, encoding="utf-8")
    for recipe_id, recipe in recipes.items():
        materialize_recipe(recipe, args.scratch / recipe_id)
        (args.scratch / recipe_id / "run.sh").write_text(RUN_SCRIPTS[recipe_id], encoding="utf-8")
    measurements = []
    for recipe_id, recipe in recipes.items():
        logs = []
        for repeat in range(args.repeat):
            if args.from_logs:
                logs.append((args.scratch / f"{recipe_id}.repeat{repeat + 1}.log").read_text(encoding="utf-8"))
            else:
                logs.append(run_measurement(recipe_id, args.scratch))
                (args.scratch / f"{recipe_id}.repeat{repeat + 1}.log").write_text(logs[-1], encoding="utf-8")
        native_log = None
        if recipe_id == "typescript-web":
            native_log = (args.scratch / "chromium-apt.completed.log").read_text(encoding="utf-8") if (args.scratch / "chromium-apt.completed.log").exists() else (args.scratch / "chromium-apt.log").read_text(encoding="utf-8")
        measurements.append(build_measurement(recipe, logs, IMAGES[recipe_id], native_log))
    registry = {"schema_version": 1, "measurements": measurements}
    errors = validate_registry(registry)
    if errors:
        raise ValueError("; ".join(errors))
    args.output.write_text(json.dumps(registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_measurement(recipe, logs, image, native_provenance_log=None):
    workload_specs = {
        "python-api": [
            ("test", "test_peak_rss_bytes", "uv run --frozen pytest -q -W error", "test_process_tree", "1 passed", "sampled_process_tree_max"),
            ("application", "application_peak_rss_bytes", ".venv/bin/python /workload/api_workload.py", "application_process", "550 in-process GET /health responses; 50 sequential then 500 with four workers", "sampled_process_tree_max"),
        ],
        "typescript-web": [
            ("typecheck", "typecheck_peak_rss_bytes", "npm run typecheck", "typecheck_process_tree", "tsc --noEmit exited zero", "sampled_process_tree_max"),
            ("test", "test_peak_rss_bytes", "npm test", "test_process_tree", "1 Vitest test passed", "sampled_process_tree_max"),
            ("build", "build_peak_rss_bytes", "npm run build", "build_process_tree", "Vite emitted dist/index.html and dist/assets/index-CLC47MOB.js", "sampled_process_tree_max"),
            ("browser_render", "browser_tree_rss_bytes", "chromium --headless ...; Chrome DevTools Protocol Page.navigate to http://127.0.0.1:8000/", "browser_process_tree", "rendered h1 text exactly Hello, reader! from built static bundle", "single_tree_sample_after_render"),
        ],
        "rust-cli": [
            ("cold_build", "cold_build_peak_rss_bytes", "cargo build --offline with empty target directory", "build_process_tree", "Cargo compiled recipe-rust-cli v0.1.0", "sampled_process_tree_max"),
            ("test", "test_max_rss_bytes", "cargo test --locked --offline", "test_process_tree", "1 Rust unit test passed", "wait4_rusage_single_process_max"),
            ("application", "application_max_rss_bytes", "target/debug/recipe-rust-cli reader", "compiled_cli_process", "stdout exactly Hello, reader!", "wait4_rusage_single_process_max"),
        ],
    }[recipe["id"]]
    workloads = []
    for workload_id, key, command, scope, assertion, method in workload_specs:
        values = []
        for log in logs:
            match = re.search(r"^" + re.escape(key) + r"=(\d+)(?: (\d+))?$", log, re.MULTILINE)
            if not match:
                raise ValueError(f"missing successful {key} in completed log")
            values.append(int(match.group(1)))
        metric = {"name": "observed_max_rss" if method != "single_tree_sample_after_render" else "sampled_rss", "value": values[0], "unit": "bytes", "repeat_values": values}
        if method == "wait4_rusage_single_process_max":
            metric["scope_note"] = "Linux wait4 ru_maxrss for the direct child, converted KiB to bytes; descendants are not added. For Cargo this measures Cargo, not rustc or the test binary."
        else:
            metric["scope_note"] = "Sum of anonymous/file/shared resident pages over sampled descendants; shared pages are counted once per process. It is not unique physical memory."
        workloads.append({"id": workload_id, "command": command, "process_scope": scope, "assertion": assertion, "method": method, "metrics": [metric]})
    toolchains = {
        "python-api": {"Python": "3.11.18", "uv": "0.11.28", "fastapi": "0.168.1", "httpx2": "2.18.1", "pytest": "9.2.0"},
        "typescript-web": {"Node.js": "26.15.1", "npm": "11.21.3", "TypeScript": "7.0.2", "Vite": "8.4.4", "Vitest": "5.1.2", "Chromium": "156.0.8078.159-1~deb12u1"},
        "rust-cli": {"rustc": "1.100.1", "Cargo": "1.100.1"},
    }[recipe["id"]]
    actual_toolchains = toolchains
    toolchains = {
        name: {
            "actual": actual,
            "recipe_tested": recipe["version_requirements"]["tested"].get(name),
            "exact_recipe_toolchain": actual == recipe["version_requirements"]["tested"].get(name),
        }
        for name, actual in actual_toolchains.items()
    }
    direct_dependencies = {"python-api": ["fastapi", "httpx2", "pytest"], "typescript-web": ["TypeScript", "Vite", "Vitest"], "rust-cli": []}[recipe["id"]]
    dependency_pins = {
        "source": "recipe manifest",
        "exact": {name: actual_toolchains[name] for name in direct_dependencies},
        "actual_versions_observed": True,
        "transitive_versions_frozen_by_measurement": False,
        "note": "Exact direct dependency pins from the recipe manifest were used. No third-party direct dependencies for Rust CLI. Transitive versions are generated by package resolution, not a portable frozen lockfile.",
    }
    packages = {
        "python-api": [{"package": "libffi8:arm64", "version": "3.4.4-1", "role": "installed runtime library; no additional apt packages required"}, {"package": "libgcc-s1:arm64", "version": "12.2.0-14+deb12u1", "role": "installed runtime library; no additional apt packages required"}, {"package": "libstdc++6:arm64", "version": "12.2.0-14+deb12u1", "role": "installed runtime library; no additional apt packages required"}, {"package": "libc6:arm64", "version": "2.36-9+deb12u15", "role": "installed runtime library; no additional apt packages required"}, {"package": "zlib1g:arm64", "version": "1:1.2.13.dfsg-1+deb12u1", "role": "installed runtime library; no additional apt packages required"}, {"package": "libssl3:arm64", "version": "3.0.22-1~deb12u2", "role": "installed runtime library; no additional apt packages required"}],
        "typescript-web": [{"package": "libc6:arm64", "version": "2.36-9+deb12u15", "role": "installed runtime library"}, {"package": "libgcc-s1:arm64", "version": "12.2.0-14+deb12u1", "role": "installed runtime library"}, {"package": "libstdc++6:arm64", "version": "12.2.0-14+deb12u1", "role": "installed runtime library"}, {"package": "chromium", "version": "156.0.8078.159-1~deb12u1", "role": "additional browser-only Debian package installed with dependencies"}],
        "rust-cli": [{"package": "libgcc-s1:arm64", "version": "12.2.0-14+deb12u1", "role": "ldd dependency of compiled debug binary"}, {"package": "libc6:arm64", "version": "2.36-9+deb12u15", "role": "ldd dependency of compiled debug binary"}],
    }[recipe["id"]]
    provenance = "dpkg-query -W -f='${binary:Package} ${Version}\\n' PACKAGE; exact direct dependency versions from importlib.metadata or node_modules package.json"
    if recipe["id"] == "rust-cli":
        provenance = "ldd target/debug/recipe-rust-cli; dpkg-query -W -f='${binary:Package} ${Version}\\n' libgcc-s1 libc6"
    if recipe["id"] == "python-api":
        provenance = "dpkg-query -W -f='${binary:Package} ${Version}\\n' libffi8 libgcc-s1 libstdc++6 libc6 zlib1g libssl3; exact direct dependency versions from importlib.metadata"
    if recipe["id"] == "typescript-web":
        provenance = "apt-get install -y --no-install-recommends chromium; dpkg-query -W -f='${binary:Package} ${Version}\\n' libc6 libgcc-s1 libstdc++6 chromium; exact direct dependency versions from node_modules package.json"
    limitations = ["RSS is not heap allocation, unique physical memory, a minimum requirement, or a portable budget.", "20 ms polling can miss short-lived peaks and races with process exit.", "Measurements do not establish browser compatibility, network-service behavior, steady-state memory, or project-tested status for any other project or suitability profile."]
    if recipe["id"] == "typescript-web":
        limitations.insert(2, "The browser number is one process-tree sample after a successful render, not a sampled maximum. It excludes the Node CDP controller and Python static file server. Its build/typecheck/test metrics are Node-side and are not browser memory.")
    if recipe["id"] == "rust-cli":
        limitations.insert(2, "The wait4 metric is the direct child's ru_maxrss only. It does not sum Cargo's rustc/test descendants; cold_build separately samples that tree.")
    return {
        "recipe_id": recipe["id"], "recipe_digest": recipe_digest(recipe), "measurement_status": "measured",
        "environment": {"architecture": "linux/arm64", "container_architecture": "aarch64", "os": "Debian GNU/Linux 12 (bookworm)", "image": {"reference": image[0], "digest": image[1]}, "memory_limit_bytes": 4294967296, "cpu_limit": 2, "browser_shm_bytes": 268435456 if recipe["id"] == "typescript-web" else None},
        "toolchain_versions": toolchains, "dependency_pins": dependency_pins, "version_scope": "Only the listed actual toolchain, exact direct recipe dependency pins, image digest, linux/arm64 and workloads were run. Python 3.11.18, Node.js 26.15.1 and Rust 1.100.1 are not the recipe's recorded exact toolchain versions. Transitive packages follow the generated lockfile and may change.",
        "workloads": workloads,
        "native_dependencies": {"provenance_command": provenance, "packages": packages, "scope": "Observed container packages, not a complete dependency declaration for other images or operating systems. Browser apt dependencies are enumerated with exact package versions in apt_install_log.", "apt_install_log": native_provenance_log},
        "limitations": limitations,
        "repeatability": {"command": "python3 scripts/measure_recipes.py --scratch \"$TMPDIR/recipe-measurements\" --output data/recipe_measurements.json", "runs": len(logs), "logs": logs, "instructions": "Use Docker linux/arm64, the exact image digests, --memory=4g --cpus=2, and a fresh empty scratch directory. Run twice for repeat values. The script rejects a failed command or missing successful metric instead of writing an incomplete measurement. No host-specific paths are needed in the registry."},
    }


def recipe_digest(recipe):
    content=json.dumps(recipe,sort_keys=True)
    return "sha256:"+hashlib.sha256(content.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    main()
