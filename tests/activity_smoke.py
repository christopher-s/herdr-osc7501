"""Live Activity smoke runner; creates and removes only its own hc terminal.

Run with Hermes Python: python tests/activity_smoke.py --app-home PATH --evidence PATH
Uses the installed bridge, real interactive CLI, gateway, model and terminal tool.
A narrowly scoped wrapper counts Activity read attempts inside the scratch CLI.
Does not change Hermes configuration or restart existing sessions.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid


def hc(*args):
    done = subprocess.run(['hc', *args], capture_output=True, text=True, timeout=100)
    if done.returncode:
        raise RuntimeError(done.stderr or done.stdout)
    return json.loads(done.stdout)


def atomic(path, value):
    temp = path.with_suffix('.writing')
    temp.write_text(json.dumps(value), encoding='utf-8')
    os.replace(temp, path)


def instrument(counter_path):
    """Observe this scratch process's loaded bridge; no gateway/global monkeypatch."""
    counts = {}
    while True:
        for module in tuple(sys.modules.values()):
            fn = getattr(module, '_activity_read_live', None)
            if not callable(fn) or getattr(fn, '_activity_smoke_counted', False):
                continue
            filename = str(getattr(module, '__file__', ''))
            if '/plugins/herdr-osc7501/' not in filename:
                continue
            def counted(*args, _original=fn, **kwargs):
                method = args[3] if len(args) > 3 else kwargs['method']
                counts[method] = counts.get(method, 0) + 1
                atomic(counter_path, counts)
                return _original(*args, **kwargs)
            counted._activity_smoke_counted = True
            setattr(module, '_activity_read_live', counted)
            atomic(counter_path, counts)
            return
        time.sleep(.1)


def runtime_command(script, args):
    command = json.loads(subprocess.check_output(['hermes', '--print-runtime-command'], text=True))
    suffix = "runpy.run_module('hermes_cli.main', run_name='__main__', alter_sys=True)"
    if command[-1].count(suffix) != 1:
        raise RuntimeError('Unsupported Hermes launcher shape')
    command[-1] = command[-1].replace(suffix, "runpy.run_path(sys.argv.pop(1), run_name='__main__')")
    return command + [str(script), *args]


def main(args):
    root = args.app_home / 'data/hermes-activity'
    root.mkdir(parents=True, exist_ok=True)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    counter = args.evidence.with_suffix('.counts.json')
    report = {'checks': {}, 'terminal': None, 'snapshots': []}
    term = None
    try:
        launched = hc('run', '--bg', '--no-parent', '--no-notify', '--json', '--name',
                      'activity-smoke-' + uuid.uuid4().hex[:8], '--', *runtime_command(
                          Path(__file__).resolve(), ['--child', '--counter', str(counter), '--app-home', str(args.app_home)]))
        term = report['terminal'] = launched['address']
        ready = hc('wait', term, '--timeout', '45')
        report['startup'] = ready.get('reason')
        interest = dict(v=1, term=term, request_id=uuid.uuid4().hex,
                        expires_at=time.time()+6, expected_generation=None, selected=None)
        request = root / (term+'.interest.json')
        snapshot = root / (term+'.json')

        def sample_until(predicate, timeout=40):
            deadline = time.monotonic()+timeout
            while time.monotonic() < deadline:
                interest['expires_at'] = time.time()+6
                atomic(request, interest)
                try:
                    value = json.loads(snapshot.read_text())
                    if value['request_id'] == interest['request_id']:
                        interest['expected_generation'] = value['generation']
                        if predicate(value):
                            report['snapshots'].append(value)
                            return value
                except (OSError, ValueError):
                    pass
                time.sleep(.3)
            raise TimeoutError('Activity snapshot condition did not arrive')

        first = sample_until(lambda s:s['subagents']['status']=='ok' and s['processes']['status']=='ok')
        report.update(session_id=first['session_id'], profile_id=first['profile_id'], generation=first['generation'])
        report['checks']['handshake'] = True
        task = ('Acceptance smoke only. Start exactly one terminal background process with '
                'command="python -u -c \'import time; print(\"ACTIVITY_FINAL_READY\", flush=True); time.sleep(35)\'", '
                'background=true, notify=false. Do not delegate. Immediately end your turn with ACTIVITY_FINAL_IDLE. '
                'No other tool calls, file edits, configuration changes or process control.')
        hc('send', term, task)
        live = sample_until(lambda s:bool(s['processes']['rows']), timeout=60)
        process_id = live['processes']['rows'][0]['id']
        report['process_id'] = process_id
        hc('wait', term, '--timeout', '30')
        interest.update(request_id=uuid.uuid4().hex, selected={'kind':'process','id':process_id})
        sample_until(lambda s:s.get('detail') is not None and 'ACTIVITY_FINAL_READY' in '\n'.join(s['detail']['lines']))
        report['checks']['selected_process_output'] = True
        sample_until(lambda s:not s['processes']['rows'], timeout=50)
        report['checks']['completed_process_removed'] = True
        # Stable empty snapshots renew checked_at without changing content revision.
        interest.update(request_id=uuid.uuid4().hex, selected=None)
        stable = sample_until(lambda s:s['detail'] is None)
        renewed = sample_until(lambda s:s['checked_at'] >= stable['checked_at']+4)
        report['checks']['stable_revision'] = stable['revision'] == renewed['revision']
        atomic(request, dict(interest, expires_at=time.time()))
        time.sleep(3)  # Allow the bounded in-flight call to finish before measuring.
        before = json.loads(counter.read_text())
        time.sleep(5)  # Explicit no-demand measurement interval, not a terminal wait.
        after = json.loads(counter.read_text())
        report.update(rpc_counts_before=before, rpc_counts_after=after)
        report['checks']['expired_lease_stops_reads'] = before == after
        assert all(report['checks'].values()), report['checks']
    finally:
        if term:
            hc('kill', term)
            hc('rm', term)
            report['checks']['terminal_removed'] = term not in {t['address'] for t in hc('ls')['terminals']}
            for suffix in ('.interest.json', '.json'):
                path = root / (term+suffix)
                path.unlink(missing_ok=True)
        atomic(args.evidence, report)
        print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--app-home', type=Path, required=True)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--child', action='store_true')
    parser.add_argument('--counter', type=Path)
    args = parser.parse_args()
    if args.child:
        os.environ['HERDR_APP_HOME'] = str(args.app_home)
        threading.Thread(target=instrument, args=(args.counter,), daemon=True).start()
        sys.argv = ['hermes']
        from hermes_cli.main import main as cli_main
        cli_main()
    else:
        if args.evidence is None:
            parser.error('--evidence is required')
        main(args)
