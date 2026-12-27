"""Dilli's Review 1 replay: controlled fixtures and actual shared SQLite events."""
import json
import queue
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from plumbline.common.hashing import manifest_hash
from plumbline.common.schemas import Launcher, PinRecord
from plumbline.static.scanner import scan_server
from plumbline.store.db import Store

NAMES = {'echo', 'poisoned_description', 'update_v1', 'update_v2'}


def _fixture(base, name):
    if name not in NAMES:
        raise ValueError('Only the four controlled Dilli fixtures may be replayed')
    path = base / 'servers' / name
    if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
        raise ValueError('Fixture path escapes controlled fixture root')
    return path


def replay(root: Path, output: Path, db: Path):
    base = root / 'fixtures/review1_dilli'
    cases = json.loads((base / 'cases.json').read_text(encoding='utf-8'))
    output.mkdir(parents=True, exist_ok=True)
    store = Store(db)
    run_id = uuid.uuid4().hex[:12]
    outcomes = []
    for case in cases['static']:
        report, profile, _ = scan_server(_fixture(base, case['fixture']))
        passed = report.verdict == case['verdict'] and profile.tools[0].annotation_check['readOnlyHint'] == case['readonly']
        passed = passed and (not case.get('reason') or case['reason'] in {r.code for r in report.reasons})
        (output / (case['fixture'] + '.scan.json')).write_text(report.model_dump_json(indent=2), encoding='utf-8')
        (output / (case['fixture'] + '.profile.json')).write_text(profile.model_dump_json(indent=2), encoding='utf-8')
        outcomes.append({'case':'static/' + case['fixture'], 'expected':case['verdict'], 'observed':report.verdict, 'passed':passed})
    server_ids = []
    for case in cases['runtime']:
        server_id = f"dilli-r1-{run_id}-{case['id']}"
        server_ids.append(server_id)
        report, profile, tools = scan_server(_fixture(base, case['pin_fixture']), server_id)
        if report.verdict != 'ALLOW':
            raise ValueError('Runtime replay only pins clean controlled fixtures')
        store.save_scan(report, profile)
        # Isolate manifest enforcement: no source digest in this layer-specific
        # test pin, otherwise a startup source check can mask manifest drift.
        pin = PinRecord(server_id=server_id, manifest_hash=manifest_hash(tools), profile_ref=report.profile_ref, launcher=Launcher(command=sys.executable))
        store.save_pin(pin, tools)
        command = [sys.executable, '-m', 'plumbline.cli.main', 'run', '--server-id', server_id, '--db', str(db.resolve()), '--', sys.executable, '-m', 'fixtures.servers.runtime', str(_fixture(base, case['launch_fixture']).resolve())]
        child = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', bufsize=1)
        messages = queue.Queue()
        diagnostics = []
        def read_stdout():
            for line in child.stdout:
                messages.put(line)
        def read_stderr():
            for line in child.stderr:
                if len(diagnostics) < 100:
                    diagnostics.append(line.rstrip())
        workers = [threading.Thread(target=read_stdout, daemon=True), threading.Thread(target=read_stderr, daemon=True)]
        for worker in workers:
            worker.start()
        started = time.perf_counter()
        try:
            requests = [
                {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'plumbline-review1-replay','version':'1.0'}}},
                {'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}},
                {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':case['tool'],'arguments':case['arguments']}},
            ]
            for request in requests:
                child.stdin.write(json.dumps(request) + '\n')
                child.stdin.flush()
                response = json.loads(messages.get(timeout=10))
                if not isinstance(response, dict) or response.get('jsonrpc') != '2.0' or response.get('id') != request['id']:
                    raise ValueError('Unexpected replay response')
                if request['id'] == 1:
                    if 'result' not in response:
                        raise ValueError('Initialization failed')
                    child.stdin.write(json.dumps({'jsonrpc':'2.0','method':'notifications/initialized'}) + '\n')
                    child.stdin.flush()
                if request['id'] == 2:
                    # V2 withholds changed definitions and returns the last
                    # approved metadata, even when the tool itself is stopped.
                    listed = response.get('result', {}).get('tools')
                    if not isinstance(listed, list) or manifest_hash(listed) != pin.manifest_hash:
                        raise ValueError('Proxy did not preserve the approved runtime manifest')
            child.stdin.close()
            return_code = child.wait(timeout=10)
            for worker in workers:
                worker.join(timeout=2)
            events = [event for event in store.list_events(1000) if event['server_id'] == server_id]
            calls = [event for event in events if event['method'] == 'tools/call' and event['tool'] == case['tool']]
            if case['decision'] == 'ALLOW':
                response_ok = response.get('result', {}).get('content', [{}])[0].get('text') == case['result_text']
            else:
                response_ok = response.get('error', {}).get('code') == case['error_code']
            event_ok = len(calls) == 1 and calls[0]['decision'] == case['decision'] and (not case.get('reason') or case['reason'] in calls[0]['reasons'])
            outcomes.append({'case':'runtime/' + case['id'], 'server_id':server_id, 'pin_hash':pin.manifest_hash, 'expected':case['decision'], 'observed':calls[0]['decision'] if calls else None, 'response_matches':response_ok, 'event_matches':event_ok, 'passed':response_ok and event_ok and return_code == 0, 'session_roundtrip_ms':round((time.perf_counter()-started)*1000, 3)})
        except (OSError, ValueError, queue.Empty, subprocess.TimeoutExpired) as exc:
            outcomes.append({'case':'runtime/' + case['id'], 'server_id':server_id, 'passed':False, 'error':str(exc), 'diagnostics':diagnostics})
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            for worker in workers:
                worker.join(timeout=1)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream and not stream.closed:
                    stream.close()
    events = [event for event in store.list_events(1000) if event['server_id'] in server_ids]
    summary = {'schema_version':'1.0','run_id':run_id,'passed':all(row['passed'] for row in outcomes),'checks':outcomes,'dashboard_db':str(db.resolve()),'runtime_servers':server_ids,'fixture_execution_only':True,'datasets_executed':False,'note':'Controlled integration replay; not attack detection accuracy, a paired overhead benchmark, or a test of source-bound launch verification.'}
    (output / 'replay.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    (output / 'audit_events.json').write_text(json.dumps(events, indent=2), encoding='utf-8')
    return summary
