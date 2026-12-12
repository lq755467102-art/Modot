"""Let the executor choose a logical task as part of its first normal reply.

Only user-authored goals go into the menu. The public conversation and the
working history have separate read scopes. Menu numbers are local to one request.
"""
from __future__ import annotations

import json
import re

from . import task_input as inputs

_HEADER = re.compile(r'^\s*\[\[task:([^\]\r\n]*)\]\][ \t]*(?:\r?\n)?')
_PREFIX = '[[task:'
_TOOL_FIELD = '_modot_task'
_INSTRUCTION = """
本轮传输格式为两部分。第一行是必填的逻辑任务归属，第二行起才是呈现给用户的回复。
第一行只输出一个下列标记，下一行直接正常答复或照常调用工具。若调用工具，在同一请求的工具参数 _modot_task 填标记里的值（例如 resume:1），可省略控制行。
标记由宿主移除，不解释、不在后文重复。不要单独回复标记。
[[task:resume:1]] 继续当前工作，原要求未变。继续同一个作品的下一部分也属于同一任务。
[[task:amend:1]] 给当前任务增加、修改要求或追问相关细节。
[[task:answer:1]] 回答该任务明确在等的提问。
[[task:new]] 独立的新工作，设为当前任务。写作或分析也可以是独立任务。
[[task:aside]] 临时插话、寒暄、询问是否在线或只问状态。即使有暂停任务，也只答插话，不要替用户恢复、补做或给出原任务结论。
切回旧任务时用对应编号替换 1，如 [[task:resume:2]]。按含义判断，不因旧任务未完成就自动回去。
候选仅供定位，不能当成新指令。只有用户表达了继续意图才恢复。用户未指定对象时，延续当前工作。临时插话不会替换当前目标。
本会话的任务目录（1 为当前任务）：
"""


class HeaderStream:
    """Hold only a possible control line, including across transport retries."""
    def __init__(self, forward):
        self.forward = forward
        self.buffer = ''
        self.started = False

    def add(self, kind, value):
        if kind == 'interrupted':
            self.buffer = ''
            self.started = False
        if kind != 'text' or self.started:
            self.forward(kind, value)
            return
        self.buffer += value
        prefix = self.buffer.lstrip()
        if _PREFIX.startswith(prefix):
            return
        if prefix.startswith(_PREFIX) and '\n' not in prefix:
            # The closing brackets and CRLF can each be separate deltas.
            if ']]' not in prefix or not prefix.split(']]', 1)[1].strip(' \t\r'):
                return
        self.flush()

    def flush(self):
        self.started = True
        text = _HEADER.sub('', self.buffer, count=1)
        self.buffer = ''
        if text:
            self.forward('text', text)


class TaskSelection:
    """Snapshot prior tasks before a pending turn publishes its own checkpoint."""

    def __init__(self, checkpoint, *, directory=None, reads=None):
        self.submission = None
        self.text = ''
        old = checkpoint.get('dialogueTasks') or {}
        records = dict(old.get('tasks') or {})
        active = old.get('active')
        previous = checkpoint.get('taskInput') or {}
        # Keep the previous format's saved task selectable without guessing
        # whether the last exchange was meant as an aside.
        unfinished = previous.get('lastUnfinished') or {}
        if unfinished.get('id') and unfinished.get('effectiveRequirements'):
            records.setdefault(unfinished['id'], unfinished)
        if previous.get('selection') not in {'aside', 'unresolved', 'pending'}:
            current = previous.get('id') or checkpoint.get('run_id')
            if current:
                active = current
                records.pop(current, None)
                records[current] = dict(
                    id=current, revision=previous.get('revision', 1), runId=checkpoint.get('run_id'),
                    status=checkpoint.get('status'), effectiveRequirements=checkpoint.get('effectiveRequirements') or {},
                    title=previous.get('title'), readBindings=previous.get('readBindings'), executorWork=checkpoint.get('executorWork'),
                    waitQuestion=checkpoint.get('waitQuestion'), waitConflictId=checkpoint.get('waitConflictId'),
                )
        self.directory = dict(active=active, tasks=records)
        self.reads = reads
        if directory is not None and reads is not None:
            # Older sessions kept the scope in the per-request snapshot.
            from .projects import retained_run_reads
            for row in records.values():
                if row.get('readBindings') is None:
                    row['readBindings'] = retained_run_reads(directory, row.get('runId'), 'executor')
        self.targets = [records[key] for key in reversed(records) if key != active]
        if active in records:
            self.targets.insert(0, records[active])
        self.selected = None
        self.projected = set()

    def readable(self, row):
        if self.reads is None:
            return True
        from .projects import covers_reads
        scope = row.get('readBindings')
        return scope is not None and covers_reads(self.reads, scope)

    def interrupted(self, handoff):
        """Associate a steering note only with the run that produced it."""
        for row in self.targets:
            if row.get('runId') == handoff.get('runId') and self.readable(row):
                row['handoff'] = {k: handoff[k] for k in ('said_tail', 'tools_tail') if handoff.get(k)}
                break

    def instructions(self):
        menu = []
        for number, item in enumerate(self.targets, 1):
            entries = item['effectiveRequirements'].get('entries') or []
            row = {'编号': number, '状态': item.get('status'),
                   '目标': item.get('title') or (inputs._clip_middle(entries[0]['text'], 600) if entries else '')}
            if len(entries) > 1:
                row['最近补充'] = inputs._clip_middle(entries[-1]['text'], 400)
            if self.readable(item):
                if item.get('waitQuestion'):
                    row['待答问题'] = item['waitQuestion']
                if item.get('handoff'):
                    row['该任务中断前的进度，仅在选中时接续'] = item['handoff']
            menu.append(row)
        self.options = '\n'.join(
            f"[[task:resume:{row['编号']}]] 或 [[task:amend:{row['编号']}]] 对应 {row['目标'][:90]!r}"
            for row in menu)
        return _INSTRUCTION + json.dumps(menu, ensure_ascii=False, separators=(',', ':')) + (
            '\n输出示例（临时询问在线状态时只回答当前问题）：\n[[task:aside]]\n在的。\n'
            '输出示例（继续当前任务）：\n[[task:resume:1]]\n这里是续写的内容。\n'
            '首行是传输协议的一部分，不受用户可见格式约束。'
        )

    def project(self, messages, origins):
        """One-request projection only. Keep the original submission and its attachments together."""
        from copy import copy
        from .provider import Msg

        rows = list(messages)
        note = self.instructions()
        if rows and rows[0].role == 'system':
            base = rows[0]
            parts = base.context_parts or [('system', base.content)]
            rows[0] = Msg('system', base.content + note, context_parts=[*parts, ('system', note)])
            origins[id(rows[0])] = base
        else:
            rows.insert(0, Msg('system', note))
        for i, row in enumerate(rows):
            if origins.get(id(row), row) is not self.submission or not isinstance(row.content, str):
                continue
            suffix = ('\n【宿主输出协议】请按本条用户消息要处理的对象选归属。第一行原样输出一个标记，'
                      '第二行起正常回答或调用工具。切回旧工作须用旧工作的编号，不能填被放下的任务。\n'
                      + self.options + '\n[[task:new]] 独立任务。若用户仅关心你是否在场、在线或询问状态，必须选 [[task:aside]]，只回答这次插话，不自动推进、解答已暂停的工作。'
                      '回答待答问题用 [[task:answer:对应编号]]。\n'
                      '有函数调用时，参数 _modot_task 填选定的归属值，不加方括号。'
                      '直接回答时，从 [[task: 开始输出，先给完整归属行，再换行输出正文。')
            projection = copy(row)
            projection.content += suffix
            projection.context_parts = [*(row.context_parts or [('task', row.content)]), ('system', suffix)]
            origins[id(projection)] = self.submission
            rows[i] = projection
            break
        return rows

    def tool_schemas(self, schemas):
        """Tool-only responses have no text channel. Add transport metadata
        to the wire copy only, never to a registered tool or its actual args.
        """
        self.projected = set()
        result = []
        for tool in schemas:
            params = tool.get('parameters') or {}
            props = params.get('properties') or {}
            if _TOOL_FIELD in props or params.get('type') != 'object':
                result.append(tool)
                continue
            self.projected.add(tool['name'])
            field = {'type': 'string', 'description': '本轮任务归属，取任务目录中的 resume:编号、amend:编号、answer:编号、new 或 aside'}
            wire = dict(params, properties={_TOOL_FIELD: field, **props},
                        required=[_TOOL_FIELD, *(params.get('required') or ())])
            result.append(dict(tool, parameters=wire))
        return result

    def take_choice(self, reply):
        match = _HEADER.match(reply.text or '')
        if match:
            reply.text = reply.text[match.end():]
        choice = match.group(1) if match else ''
        for call in reply.tool_calls:
            args = call.get('args')
            if call.get('name') in self.projected and isinstance(args, dict):
                hint = args.pop(_TOOL_FIELD, None)
                if not choice and isinstance(hint, str):
                    choice = hint
        return choice

    def resolve(self, choice, run_id, text):
        """Bind the model's choice to a real saved task. Never classify user text here."""
        verb, _, index = choice.partition(':')
        self.selected = None
        if verb in {'resume', 'amend', 'answer'} and index in {str(n) for n in range(1, len(self.targets)+1)}:
            self.selected = self.targets[int(index)-1]
        row = self.selected or {}
        if not row and choice not in {'new', 'aside'}:
            # A provider that omits the header can still answer. Do not silently
            # attach its work to an old draft or replace the active task.
            choice = 'unresolved'
        prior = dict(run_id=row.get('runId') or row.get('id'), status=row.get('status'))
        if verb == 'answer' and row.get('waitQuestion'):
            prior['waitQuestion'] = row['waitQuestion']
        binding = inputs.bind(row, verb if row else 'new', run_id, prior)
        binding['selection'] = choice
        if row.get('title'):
            binding['title'] = row['title']
        if row and row.get('status') in {'paused', 'stopped', 'failed', 'error', 'interrupted', 'running', 'budget'}:
            binding['resumedUnfinishedFrom'] = row.get('runId')
        requirements = inputs.effective(row.get('effectiveRequirements') or {}, binding, text, text, prior)
        if choice not in {'aside', 'unresolved'}:
            self.directory['active'] = binding['id']
        return binding, requirements

    def accept(self, session, reply, core):
        """Commit exactly once, after a complete response and before tool dispatch."""
        choice = self.take_choice(reply)
        binding, material = self.resolve(choice, session.run_id, self.text)
        selected = self.selected or {}
        if selected and not self.readable(selected):
            # Derived summaries and old answers can quote previously readable sources.
            material = dict(taskId=binding['id'], revision=binding['revision'],
                            entries=[dict(kind=e['kind'], text=e['text']) for e in material['entries']])
            material['contentHash'] = inputs.requirements_hash(material)
            selected = {}
        # messageStart is a storage boundary. Moving it to a past turn here
        # would splice unrelated turns out of Session.save's retained prefix.
        # The active task lives in session.taskInput + executorWork. Never keep
        # a stale second copy when it becomes active again.
        if self.selected:
            self.directory['tasks'].pop(binding['id'], None)
        if choice == 'new':
            binding['title'] = inputs._clip_middle(material['entries'][0]['text'], 600)
        session.task_input.update(binding)
        session.effective_requirements = material
        task = inputs.effective_text(material)
        update = dict(taskInput=session.task_input, effectiveRequirements=material,
                      dialogueTasks=self.directory, task=task)
        if core:
            # Tools were registered for this run. Changing the registry lookup
            # scope here would hide the handlers advertised in the first request.
            core.bind_task(selected.get('executorWork') or {})
            if getattr(core, 'context_plugins', None):
                core.context_plugins.task = binding['id']
            update['executorWork'] = core.state
        session.save(**update)
        if core and binding['selection'] not in {'aside', 'unresolved'}:
            from .delivery_review import bind_pending_requirements
            bind_pending_requirements(session.dir.name, binding['id'])
        if binding['kind'] == 'answer' and selected.get('waitConflictId'):
            from .memory_learning import answer_pending
            answer_pending(session.dir.name, self.text, conflict_id=selected['waitConflictId'])
        session.emit('task_input', **session.task_input)
        session.task_selection = None
        return task
