"""Compare the CPU cost of two component variants with TouchDesigner's Perform DAT.

In TouchDesigner, with the timeline playing:

    exec(open('PATH/TO/benchmark.py').read())
    bench = Start(net, {'baseline': comp_a, 'candidate': comp_b}, drive, read)
    # wait until bench.status is 'done', then:
    print(bench.text)

drive(comp, i)  Writes the inputs for frame i. Called once per frame.
read(comp)      Returns the outputs as plain numbers, strings, lists or dicts. The
                variants must return equal values, or there is no verdict.
count(comp)     Optional. A running total of the work done, such as callback calls.
                It must rise by the same amount in both variants.
select(label)   Optional. Switches a setting before each trial, outside the timing.
                Use it when both labels name the same COMP.

Start() records several trials per variant in alternating order and writes one raw
file per trial to a new folder. Cancel() stops early. Both restore the custom
parameters of the variants and delete the recorder. Nothing is saved to the project.

The numbers are CPU milliseconds per frame, for operators inside the variant. They
do not measure GPU work. Outside TouchDesigner, Report(folder) analyzes a finished run.
"""
import csv
import datetime
import gzip
import json
import statistics
import sys
import types
from pathlib import Path

KEY = '_td_tools_benchmark'
WARMUP, SETTLE, PAD, DRAIN = 30, 15, 4, 15
MIN_PAIRS = 3           # fewer pairs give no verdict
MIN_CHANGE = 0.05       # relative change that counts as a difference
MIN_MS = 0.005          # absolute change that counts; the Perform DAT rounds to 0.001 ms
CALLBACK = """import sys

def onTrigger(performOp):
    runner = getattr(sys.modules.get('%s'), 'runner', None)
    if runner is not None:
        runner.capture(performOp)
""" % KEY


# Analysis: plain Python, works outside TouchDesigner.

def InScope(row, scope):
    """True when a Perform DAT row belongs to the COMP at scope or to something inside it."""
    path = row['path'] or (row['info'] if row['category'] == 'script' else '')
    return path == scope or path.startswith(scope.rstrip('/') + '/')


def SelfTimeShare(rows):
    """Share of nested rows whose time equals their interval without the rows nested in them.

    Close to 1 means the time column is self time, so times can be added.
    """
    timed = [r for r in rows if r['time'] and r['start'] and r['end'] and r['level']]
    inner, stack = [0.0] * len(timed), []
    children = [0] * len(timed)
    for i, row in enumerate(timed):
        level = int(row['level'])
        while stack and int(timed[stack[-1]]['level']) >= level:
            stack.pop()
        if stack and int(timed[stack[-1]]['level']) == level - 1:
            inner[stack[-1]] += float(row['end']) - float(row['start'])
            children[stack[-1]] += 1
        stack.append(i)
    good = [abs(float(r['end']) - float(r['start']) - inner[i] - float(r['time'])) <= 0.004 + 0.002 * children[i]
            for i, r in enumerate(timed) if children[i]]
    return sum(good) / len(good) if good else None


def TrialStats(rows, scope, frames):
    """Mean cook, script and combined time per frame inside scope, and the largest entries."""
    cook = script = 0.0
    entries = {}
    for row in rows:
        if row['category'] not in ('cook', 'script') or not row['time'] or not InScope(row, scope):
            continue
        ms = float(row['time'])
        if row['category'] == 'cook':
            cook += ms
        else:
            script += ms
        name = (row['path'] or row['info'])[len(scope):].lstrip('/') or '.'
        entry = entries.setdefault(row['category'] + ' ' + name, [0.0, 0])
        entry[0] += ms
        entry[1] += 1
    share = SelfTimeShare(rows)
    top = sorted(entries.items(), key=lambda e: -e[1][0])[:8]
    return {'cook_ms': cook / frames, 'script_ms': script / frames, 'total_ms': (cook + script) / frames,
            'self_time_share': share, 'records': sum(e[1] for e in entries.values()),
            'top': {name: {'ms': ms / frames, 'records': n} for name, (ms, n) in top}}


def Compare(baseline, candidate):
    """Compare trial means. A verdict needs separate ranges and a change that is large enough."""
    a, b = statistics.median(baseline), statistics.median(candidate)
    result = {'baseline_ms': a, 'candidate_ms': b, 'change_ms': b - a, 'change_percent': 100 * (b - a) / a if a else None,
              'baseline_range': [min(baseline), max(baseline)], 'candidate_range': [min(candidate), max(candidate)],
              'paired_changes_ms': [y - x for x, y in zip(baseline, candidate)]}
    apart = min(candidate) > max(baseline) or max(candidate) < min(baseline)
    if min(len(baseline), len(candidate)) < MIN_PAIRS:
        verdict = 'not enough trials'
    elif apart and abs(b - a) >= MIN_MS and abs(b - a) >= MIN_CHANGE * a:
        verdict = 'slower' if b > a else 'faster'
    else:
        verdict = 'no clear difference'
    return {**result, 'verdict': verdict}


def Report(folder):
    """Analyze a finished run from its files. Returns the result and writes report.json."""
    folder = Path(folder)
    run_info = json.loads((folder / 'run.json').read_text())
    labels, trials, problems = run_info['labels'], [], []
    for trial in run_info['trials']:
        with gzip.open(folder / trial['file'], 'rt', newline='') as stream:
            rows = list(csv.DictReader(stream))
        seen = len({r['capture_frame'] for r in rows})
        if seen != run_info['frames']:
            problems.append('%s has %d frames, expected %d' % (trial['file'], seen, run_info['frames']))
        trials.append({**trial, **TrialStats(rows, run_info['paths'][trial['label']], max(seen, 1))})
    if len(trials) != 2 * run_info['pairs']:
        problems.append('the run stopped after %d of %d trials' % (len(trials), 2 * run_info['pairs']))
    if any(t['output'] != trials[0]['output'] for t in trials):
        problems.append('the variants returned different outputs')
    if any(t['work'] != trials[0]['work'] for t in trials) or any(t['work'] == 0 for t in trials):
        problems.append('the variants did different amounts of work, or none')
    if any(not t['records'] for t in trials):
        problems.append('a trial recorded nothing inside the variant')
    if any((t['self_time_share'] or 0) < 0.98 for t in trials):
        problems.append('recorded times overlap in this TouchDesigner build, so they cannot be added')
    by = {label: [t for t in trials if t['label'] == label] for label in labels}
    metrics = {}
    if all(by.values()):
        for metric in ('total_ms', 'cook_ms', 'script_ms'):
            metrics[metric] = Compare(*[[t[metric] for t in by[label]] for label in labels])
    result = {'valid': not problems, 'problems': problems, 'labels': labels,
              'verdict': metrics['total_ms']['verdict'] if metrics and not problems else 'invalid',
              'metrics': metrics, 'trials': trials, 'run': {k: v for k, v in run_info.items() if k != 'trials'}}
    (folder / 'report.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def Text(result):
    """The report as a few lines of text."""
    a, b = result['labels']
    lines = ['%s compared with %s: %s' % (b, a, result['verdict'])]
    lines += ['  problem: ' + p for p in result['problems']]
    for metric, m in result['metrics'].items():
        change = '' if m['change_percent'] is None else ' (%+.0f%%)' % m['change_percent']
        lines.append('  %-9s  %s %.4f [%.4f to %.4f]   %s %.4f [%.4f to %.4f]   change %+.4f%s' % (
            (metric, a, m['baseline_ms'], *m['baseline_range'], b, m['candidate_ms'], *m['candidate_range'], m['change_ms'], change)))
    lines.append('  CPU ms per frame inside each variant: median [range] of %d trials with %d frames. GPU work is not measured.' % (
        result['run']['pairs'], result['run']['frames']))
    skipped = [t.get('skipped_frames', 0) for t in result['trials']]
    if any(skipped):
        lines.append('  TouchDesigner skipped %d frames during recording. Skipped frames are not in the averages.' % sum(skipped))
    return '\n'.join(lines)


# Recording: inside TouchDesigner.

class Benchmark:
    def __init__(self, net, variants, drive, read, count, select, frames, pairs, output):
        import td
        self.td = td
        if len(variants) != 2:
            raise ValueError('Give exactly two variants: baseline first, then candidate.')
        if frames < 10 or pairs < 1:
            raise ValueError('Use at least 10 frames and one pair.')
        for comp in variants.values():
            if net == comp or net.path.startswith(comp.path + '/'):
                raise ValueError('net must be outside both variants: the recorder is created there.')
        busy = [o.path for o in td.op('/').findChildren(type=td.performDAT) if o.par.active.eval()]
        if busy:
            raise RuntimeError('Another Perform DAT is recording: ' + ', '.join(busy))
        if net.op('benchmark_recorder') is not None:
            raise RuntimeError('benchmark_recorder already exists in ' + net.path)
        self.labels, self.variants = list(variants), dict(variants)
        if self.variants[self.labels[0]] == self.variants[self.labels[1]] and select is None:
            raise ValueError('Both labels name the same COMP. Pass select to switch between them.')
        self.drive, self.read, self.count, self.select = drive, read, count, select
        self.frames, self.pairs = int(frames), int(pairs)
        self.order = [label for i in range(self.pairs) for label in (self.labels if i % 2 == 0 else self.labels[::-1])]
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        self.folder = Path(output) if output else Path(td.project.folder) / 'benchmarks' / stamp
        self.folder.mkdir(parents=True, exist_ok=False)
        self.saved = [(p, p.val) for comp in {c.path: c for c in self.variants.values()}.values() for p in comp.customPars
                      if str(p.mode).endswith('CONSTANT') and not p.readOnly and p.style not in ('Pulse', 'Momentary', 'Header', 'Sequence')]
        self.info = {'labels': self.labels, 'paths': {k: c.path for k, c in self.variants.items()}, 'order': self.order,
                     'frames': self.frames, 'pairs': self.pairs, 'touchdesigner': td.app.build, 'system': td.app.osName,
                     'rate': net.time.rate, 'realtime': bool(td.project.realTime), 'trials': []}
        self.status, self.result, self.text, self.error = 'recording', None, '', None
        self.recorder = net.create(td.performDAT, 'benchmark_recorder')
        self.callbacks = self.recorder.par.callbacks.eval()
        self.callbacks.text = CALLBACK
        self.recorder.par.triggermode, self.recorder.par.triggerthreshold = 'threshold', 0
        for par in self.recorder.pars('log*'):
            par.val = par.name in ('logcook', 'logscript', 'logframelength')
        self.index, self.capturing = -1, False

    def _later(self):
        self.td.run('args[0]()', self._step, delayFrames=1)

    def _restore(self):
        for par, value in self.saved:
            if par.valid and par.val != value:
                par.val = value

    def _next(self):
        self.index += 1
        if self.index == len(self.order):
            self._finish()
            return
        self.label = self.order[self.index]
        self.comp = self.variants[self.label]
        self._restore()
        if self.select is not None:
            self.select(self.label)
        self.phase, self.frame, self.input, self.raw = 'warmup', 0, 0, []
        self._later()

    def capture(self, dat):
        """Called by the Perform DAT once per recorded frame. Only copies the table."""
        if self.capturing:
            frame = int(self.td.absTime.frame)
            if not self.raw or self.raw[-1][0] != frame:
                self.raw.append((frame, [[cell.val for cell in row] for row in dat.rows()]))

    def _drive(self):
        self.drive(self.comp, self.input)
        self.input += 1

    def _step(self):
        if self.status != 'recording':
            return
        try:
            self.frame += 1
            if self.phase == 'warmup':
                self._drive()
                if self.frame >= WARMUP:
                    self.phase, self.frame = 'settle', 0
            elif self.phase == 'settle':
                if self.frame >= SETTLE:
                    self.before = self.count(self.comp) if self.count else None
                    self.recorder.par.clear.pulse()
                    self.capturing = True
                    self.recorder.par.active = True
                    self.phase, self.frame = 'record', 0
            elif self.phase == 'record':
                self._drive()
                if self.frame >= self.frames + 2 * PAD:
                    self.capturing = False
                    self.recorder.par.active = False
                    self.phase, self.frame = 'drain', 0
            elif self.frame >= DRAIN:
                self._save()
                self._next()
                return
            self._later()
        except Exception as exc:
            self.error = repr(exc)
            self._close('failed')
            raise

    def _save(self):
        kept = self.raw[PAD:PAD + self.frames]
        if len(kept) < self.frames:
            raise RuntimeError('Only %d of %d frames were recorded.' % (len(kept), self.frames))
        name = '%02d-%s.csv.gz' % (self.index + 1, self.label)
        with gzip.open(self.folder / name, 'wt', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['capture_frame'] + kept[0][1][0])
            for frame, rows in kept:
                writer.writerows([frame] + row for row in rows[1:])
        self.info['trials'].append({
            'file': name, 'label': self.label, 'output': json.loads(json.dumps(self.read(self.comp))),
            'work': self.count(self.comp) - self.before if self.count else None,
            'skipped_frames': kept[-1][0] - kept[0][0] + 1 - len(kept)})
        self.raw = []
        (self.folder / 'run.json').write_text(json.dumps(self.info, indent=1) + '\n')

    def _finish(self):
        self._close('done')
        self.result = Report(self.folder)
        self.text = Text(self.result)
        print(self.text)
        print('Files: %s' % self.folder)

    def _close(self, status):
        self.status, self.capturing = status, False
        sys.modules[KEY].runner = None
        for made in (self.recorder, self.callbacks):
            if made.valid:
                made.destroy()
        self._restore()


def Start(net, variants, drive, read, count=None, select=None, frames=120, pairs=4, output=None):
    """Start a comparison. Returns at once; the recording runs over the next frames."""
    module = sys.modules.setdefault(KEY, types.ModuleType(KEY))
    if getattr(module, 'runner', None) is not None:
        raise RuntimeError('A benchmark is already running. Call Cancel() to stop it.')
    module.runner = None
    runner = Benchmark(net, variants, drive, read, count, select, frames, pairs, output)
    module.runner = runner
    try:
        runner._next()
    except Exception:
        runner._close('failed')
        raise
    return runner


def Cancel():
    """Stop the running comparison, restore the variants and delete the recorder."""
    runner = getattr(sys.modules.get(KEY), 'runner', None)
    if runner is not None:
        runner._close('cancelled')
