#!/usr/bin/env python3
"""Task-context CLI, bounded lifecycle context and a local stdio MCP interface."""
import argparse
import json
import sqlite3
from pathlib import Path
import re
import sys

if __name__ == "__main__" and (__package__ or Path(__file__).resolve().parent.name == "_core"):
    raise SystemExit("Use the notepass entry point.")

if __package__:
    from .checkpoints import Checkpoints, ExperienceBook, key, sensitive
    from .retrieval import SearchIndex, applicability_terms, query_terms, terms
else:
    from checkpoints import Checkpoints, ExperienceBook, key, sensitive
    from retrieval import SearchIndex, applicability_terms, query_terms, terms

VERSION = '0.5.0'
CHANGE_SIGNAL = re.compile(r'增加|新增|改成|还要|失败|报错|需求|约束|重新|另外|补充|不符合|\b(?:instead|failed|also|requirement)\b', re.I)


def classify(prompt, active_task=False):
    text = prompt.strip()
    if sensitive(text) or ExperienceBook.CREDENTIAL.search(text):
        return {'mode': 'sensitive', 'reassess': False, 'research_channels': []}
    # Language preferences and quoted source prose describe the current question.
    text = re.sub(r'^(?:请)?(?:继续)?用(?:中文|英文|英语|汉语)回答[：:，,\s]*', '', text)
    quote_span = r'"[^"\n]*"|\'[^\'\n]*\'|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|`[^`]*`'
    header = re.split(r'[：:\n]', text, maxsplit=1)[0][:250]
    text_edit = re.match(r'^(?:请|帮我)?(?:把|将)(?:这(?:句话|段文字|行文字|个词)|(?:文字|文本|句子|词语|文章|名单|表格)(?:中|里|内|的)).{0,100}(?:改成|替换成|改为|替换为|换成|统一为)', header)
    # A supplied translation/summary body is source prose. Instructions about
    # the current task may continue across punctuation, including a colon.
    supplied_source = re.match(r'^(?:请)?(?:帮我)?(?:翻译|把这(?:句|段).*翻译|translate\b|总结(?:以下|下面|这(?:段|篇|份|些)|所附))', header, re.I)
    transform = text_edit or re.match(r'^(?:请)?(?:帮我)?(?:翻译|把这(?:句|段).*翻译|translate\b|总结|summari[sz]e\b)', header, re.I)
    source_parts = re.split(r'[：:\n]', text, maxsplit=1)
    quoted_source = (re.match(quote_span, source_parts[1].lstrip()) if len(source_parts) == 2
                     else re.search(quote_span, text))
    if transform and quoted_source:
        # Mask quoted source spans while retaining subsequent action clauses.
        text = re.sub(quote_span, ' ', text)
    elif supplied_source:
        text = header
    header = re.split(r'[：:\n]', text, maxsplit=1)[0][:250]
    mechanical = re.search(r'机械替换|格式清理|统一替换|统一标点|清理空格|删除多余空行|修正错别字', header)
    building_tool = re.search(r'(?:写|编写|实现|开发|设计|搭建|重构|做|制作).{0,55}(?:功能|脚本|程序|系统|工具|代码|接口|网站|网页|应用|小程序|海报)', header)
    development_signal = re.search(r'修复|新增.{0,30}(?:功能|测试)|增加.{0,30}功能|回归测试|单元测试|编写|开发|重构', header)
    action_verbs = r'(?:开发|实现|搭建|修复|排查|重构|优化|测试|调试|集成|部署|发布|设计|编写|安装|配置|验证)'
    # Source spans above are already masked. A mixed request needs an action
    # clause; wording checks and mere mentions of execution keep their identity.
    mixed_clauses = re.finditer(r'(?:并|然后|再|同时)\s*(?:(?:请|帮我|重新|先)\s*)*(' + action_verbs + r')([^，,。；;\n]*)', text)
    text_target = r'^\s*(?:这(?:个|些|段)?|那(?:个|些|段)?|当前|现有)?(?:词语?|措辞|语句|句子|句话|文字|文本|翻译|译文|用词|表述|摘要|总结)(?:的|是否|有无|准确|通顺|正确|用法|含义|意思|表达|\s|$)'
    mixed_action = any(not (clause.group(1) in {'优化', '测试', '验证'} and re.match(text_target, clause.group(2))) for clause in mixed_clauses)
    # Only the requested deliverable counts. A quoted sentence is source material.
    screenplay = re.match(
        r'^(?:请|帮我|请帮我)?翻译(?:整[个本部套]|全剧|第[一二三四五六七八九十\d-]+[集场])(?:的)?(?:剧本|台词|对白)',
        header)
    screenplay = screenplay and not re.search(r'什么意思|是什么|怎么说|如何表达', header)
    if (text_edit or (mechanical and not building_tool and not development_signal)) and not mixed_action:
        return {'mode': 'light', 'reassess': False, 'research_channels': []}
    if re.match(r'^(?:请)?(?:帮我)?(?:翻译|把这(?:句|段).*翻译|translate\b|润色这句话|今天几号|现在几点|总结|summari[sz]e\b|把这(?:句话|段文字|行文字|个词).{0,100}(?:改成|替换成|改为))', header, re.I) and not (mixed_action or screenplay):
        return {'mode': 'light', 'reassess': False, 'research_channels': []}
    artifact_change = bool(re.match(r'^(?:请|帮我)?(?:把|将)[^，,。；;\n]{0,30}(?:按钮|页面|网页|网站|界面|导航栏|背景|布局|组件|样式|海报|图标|标题栏)[^，,。；;\n]{0,30}(?:换成|改成|改为|调成|调整为|替换为|设为|设置为|变成)', header))
    artifact_change = artifact_change and not re.search(r'^[^，,。；;\n]*(?:是什么意思|什么意思|什么含义)', header)
    work = bool(building_tool or artifact_change or re.search(r'开发|实现|搭建|修复|排查|重构|优化|测试|调试|集成|部署|发布|方案|最佳|比较|选型|研究|检索|知识库|海报|剧本|工作流|安装|配置|验证|\b(?:build|debug|implement|research|design|refactor|test)\b', text, re.I))
    action_request = bool(screenplay or building_tool or mixed_action or artifact_change or re.search(
        r'(?:^|[：:，,。；;\n])\s*(?:(?:请|帮我|我想|我要|现在|然后|并|再|同时|还要|另外)\s*)*' + action_verbs, text))
    explicit_knowledge = bool(re.search(r'(?:查|搜|检索|查询).{0,30}(?:知识|经验|笔记)|知识库.{0,30}(?:查|搜|检索|查询)', text))
    # Explicit requests for existing deliverables, methods or operational tools.
    explicit_knowledge |= bool(re.search(
        r'(?:查|找|搜|检索).{0,28}(?:验收标准|工作手册|项目记录|交付规范|操作入口)'
        r'|(?:找个|有没有|有哪[些种]|希望有).{0,36}(?:工具|软件|库|方案)'
        r'|(?:给|提供).{0,18}(?:可复跑|可运行).{0,15}(?:入口|脚本|工具)', text))
    practical = bool(re.search(
        r'^(?:请|帮我|请帮我)?(?:输出|生成|导出|交付).{0,24}(?:CSV|JSON|表格|清单|文档|演示稿)'
        r'|(?:项目|工程).{0,20}(?:入口|接手|接续|样本)'
        r'|(?:怎么|怎样|如何).{0,40}(?:逐个|批量|打分|排序|核验|对齐|导出)'
        r'|(?:想|需要).{0,25}(?:区别|算出|计算|核实|区分).{0,30}(?:占用|释放|概率|误差|指标|排序)', text, re.I))
    ordinary_question = bool(re.search(r'为什么|为何|什么原因|原因是什么|是什么|什么意思|几号|几点|^(?:请)?(?:解释|说明|讲解)|\b(?:why|what is|explain)\b', text, re.I))
    durable_request = re.match(
        r'^(?:请|请你|帮我)?(?:以后|今后|下次|从现在起|记住|纠正一下|from now on|remember this|next time)'
        r'.{0,100}(?:请|必须|都要|要|别|不要|应当|务必|按|先|always|never|please)', header, re.I)
    if ordinary_question and not (action_request or explicit_knowledge or practical or durable_request):
        return {'mode': 'light', 'reassess': False, 'research_channels': []}
    resume = bool(re.match(r'^(?:请|帮我)?(?:继续|接着|恢复.{0,20}进度|resume\b|continue\b)', text, re.I))
    reassess = bool(artifact_change or CHANGE_SIGNAL.search(text))
    feedback = bool(re.search(
        r'(?:以后|今后|下次|从现在起|记住|纠正一下|我纠正|之前.{0,20}(?:错了|有误)|'
        r'\b(?:remember this|correction|from now on|next time)\b)', text, re.I))
    if feedback:
        reassess = True
        work = True
    progress = bool(re.match(r'^(?:(?:请|再|就|接着|继续|然后|现在|向前|往下)\s*)*(?:推进|执行|开展|进行)(?:下?一步|后续|余下|剩余|工作|任务|验收|验证)|^(?:请|就)?按.{0,30}(?:推进|执行|继续)', text))
    progress = progress or bool(re.fullmatch(r'(?:请)?(?:开始(?:执行)?|执行|推进)(?:吧)?[。！!]?', text))
    release_request = re.search(
        r'^(?:(?:请|帮我|我们|我想|我准备|我要|我打算|把|将|先|准备|现在|可以|打算|开始).{0,60})?(?:开源|内测|试用|同步发版)'
        r"|^(?:let['’]s |please |prepare to )?(?:open[ -]source|ship|roll out)\b", header, re.I)
    substantive = active_task or resume or reassess or work or progress or action_request or explicit_knowledge or practical or release_request
    if not substantive:
        return {'mode': 'light', 'reassess': False, 'research_channels': []}
    channels = ['knowledge']
    if re.search(r'开源|仓库|github|repo', text, re.I):
        channels.append('github')
    if re.search(r'技能|skill', text, re.I):
        channels.append('skills.sh')
    if re.search(r'最新|官方|一手资料|release|current', text, re.I):
        channels.append('official-web')
    # A change signal can update the current task without opening a research channel.
    if reassess and not (work or action_request or explicit_knowledge or practical or resume or progress) and channels == ['knowledge']:
        channels = []
    route = {'mode': 'resume' if resume else 'substantive', 'reassess': reassess, 'research_channels': channels}
    if feedback:
        route['review_feedback'] = True
    return route


def hook_query(prompt):
    """Keep both endpoints and the middle. Query word selection has its own budget."""
    text = prompt.strip()
    if len(text) <= 4000:
        return text
    mid = len(text) // 2
    return ' '.join((text[:1700], text[mid - 299:mid + 299], text[-1700:]))


def hook_context(facts):
    """Keep complete JSON within the hook budget; recovery uses original event identity."""
    def render():
        return json.dumps(facts, ensure_ascii=False, separators=(',', ':'))

    def clip(value, limit):
        def size(text):
            return len(json.dumps(text, ensure_ascii=False).encode('utf-8'))
        if size(value) <= limit:
            return value
        low, high = 0, len(value)
        while low < high:
            middle = (low + high + 1) // 2
            if size(value[:middle] + '…') <= limit:
                low = middle
            else:
                high = middle - 1
        return value[:low] + '…'

    if len(render().encode('utf-8')) <= 1400:
        return render()
    truncated = set()
    facts['truncated_fields'] = []
    # These locators use the unabridged event, including long physical paths.
    if 'checkpoint' in facts or 'resume_candidates' in facts:
        facts['checkpoint_recovery'] = 'checkpoint_load(project=event.cwd,session=event.session_id)'
    if 'knowledge_candidates' in facts:
        facts['knowledge_recovery'] = 'Only for missing hits: knowledge_find(concise query,project=event.cwd)'
    for limit in (240, 120, 60):
        for field in ('project', 'session_id'):
            value = clip(facts[field], limit)
            if value != facts[field]:
                facts.setdefault(field + '_key', key(facts[field]))
                facts[field] = value
                truncated.add(field)
        for section in ('checkpoint', 'resume_candidates', 'knowledge_candidates'):
            if section not in facts:
                continue
            original = json.dumps(facts[section], ensure_ascii=False)
            rows = facts[section] if isinstance(facts[section], list) else [facts[section]]
            if isinstance(facts[section], list) and section != 'knowledge_candidates':
                rows = rows[:1]
                facts[section] = rows
            for row in rows:
                for field, value in list(row.items()):
                    if section == 'knowledge_candidates' and field == 'path':
                        continue
                    if isinstance(value, str):
                        row[field] = clip(value, limit)
                    elif isinstance(value, list):
                        row[field] = [clip(item, limit) for item in value[:1]]
            if json.dumps(facts[section], ensure_ascii=False) != original:
                truncated.add(section)
        facts['truncated_fields'] = sorted(truncated)
        if 'checkpoint' in truncated:
            facts['checkpoint_truncated'] = True
        if len(render().encode('utf-8')) <= 1400:
            return render()
    # Retain priority decisions and source pointers while dropping optional previews.
    for section, fields in (('knowledge_candidates', ('limitations', 'requirements', 'title', 'reuse_scope', 'lifecycle', 'source', 'version')),
                            ('checkpoint', ('completed', 'sources', 'constraints', 'next_steps', 'stage', 'goal')),
                            ('resume_candidates', ('goal', 'stage', 'updated_at'))):
        rows = facts.get(section, [])
        rows = rows if isinstance(rows, list) else [rows]
        for field in fields:
            for row in rows:
                if field in row:
                    del row[field]
                    truncated.add(section)
            facts['truncated_fields'] = sorted(truncated)
            if section == 'checkpoint' and section in truncated:
                facts['checkpoint_truncated'] = True
            if len(render().encode('utf-8')) <= 1400:
                return render()
    if 'knowledge_candidates' in facts:
        candidates = facts.pop('knowledge_candidates')
        truncated.add('knowledge_candidates')
        facts['truncated_fields'] = sorted(truncated)
        kept = []
        for row in candidates:
            facts['knowledge_candidates'] = kept + [row]
            if len(render().encode('utf-8')) <= 1400:
                kept.append(row)
        if kept:
            facts['knowledge_candidates'] = kept
        else:
            facts.pop('knowledge_candidates', None)
    output = render()
    if len(output.encode('utf-8')) > 1400 and 'experience' in facts:
        facts.pop('experience')
        facts['experience_status'] = 'lookup_required'
        output = render()
    if len(output.encode('utf-8')) > 1400:
        facts = {k: facts[k] for k in ('route', 'execution_allowed', 'session_id', 'project') if k in facts}
        facts['hint'] = 'Preview shortened. Load exact state and relevant evidence before reuse.'
        output = render()
    assert len(output.encode('utf-8')) <= 1400, 'hook_context_budget_exceeded'
    return output


def absolute_project(value):
    # Checkpoints may outlive a checkout. Preserve the canonical key of an
    # absolute missing path, but never derive a caller's identity from server cwd.
    return isinstance(value, str) and '\x00' not in value and Path(value).is_absolute()


class ContextRuntime:
    def __init__(self, root, home):
        self.root, self.home = Path(root).resolve(), Path(home).resolve()
        self.search = SearchIndex(self.root, self.home)
        self.checkpoints = Checkpoints(self.home)
        self.experience = ExperienceBook(self.home, self.experience_scope)

    def index(self, mirror=False, qmd=False):
        result = self.search.build(mirror or qmd)
        if qmd:
            result['semantic'] = self.search.qmd_sync()
        return result


    def experience_scope(self, project):
        """Accept the personal vault or an explicitly registered side project only."""
        if not absolute_project(str(project)) or '..' in Path(project).parts:
            return False
        try:
            path = Path(project)
            if path == path.parent or not path.is_dir() or path.resolve(strict=True) != path:
                return False
            ids = self.search.project_aliases(path)
            if any(s.startswith('company/') for s in ids):
                return False
            if path == self.root and self.search.root_origin in ids:
                return self.search.root_origin
            sides = [s for s in ids if s.startswith('side/')]
            return sides[0] if len(sides) == 1 else False
        except (ValueError, OSError, RuntimeError):
            return False

    def record_experience(self, project, session, expected_version, **fields):
        if not self.experience_scope(project):
            raise ValueError('personal_project_required')
        return self.experience.record(project, session, expected_version, **fields)

    def find(self, query, project=None, limit=5, mode='auto', include_history=False, read_only=False,
             experience_topic=None):
        project = Path.cwd() if project is None else project
        if experience_topic is not None:
            if (not self.experience_scope(project) or not isinstance(query, str)
                    or not 1 <= len(query) <= 4000 or type(limit) is not int or not 1 <= limit <= 12
                    or not isinstance(include_history, bool)):
                raise ValueError('invalid_experience_request')
            return {'status': 'ready', 'read_only': True, 'candidates': [], 'suggested_paths': [],
                    'project_experience': self.experience.find(project, query, topic=experience_topic,
                                                            history=include_history, limit=limit)}
        result = self.search.find(query, project, limit, mode, include_history, read_only=read_only)
        if self.experience_scope(project):
            try:
                matched = self.experience.find(project, query, limit=min(3, limit))
                if matched:
                    result['project_experience'] = matched
            except (ValueError, KeyError, TypeError, IndexError, OSError, RecursionError):
                result['experience_status'] = 'unavailable'
        return result

    def save_checkpoint(self, project, session, data, expected_revision):
        return self.checkpoints.save(project, session, data, expected_revision)

    def load_checkpoint(self, project, session):
        return self.checkpoints.load(project, session)

    def hook(self, event):
        if not isinstance(event, dict):
            return {}
        name = event.get('hook_event_name')
        if name not in {'SessionStart', 'UserPromptSubmit'}:
            return {}
        project = event.get('cwd')
        session = event.get('session_id')
        if (not absolute_project(project) or not isinstance(session, str)
                or not session.strip() or len(session) > 200):
            return {}
        prompt = event.get('prompt', '')
        if not isinstance(prompt, str):
            return {}
        route = classify(prompt) if name == 'UserPromptSubmit' else {'mode': 'startup', 'research_channels': []}
        if route['mode'] in {'light', 'sensitive'}:
            return {}
        steering_only = name == 'UserPromptSubmit' and not route['research_channels']
        state = (self.checkpoints.load(project, session, include_candidates=False) if steering_only
                 else self.load_checkpoint(project, session))
        checkpoint = state.get('checkpoint')
        facts = {'hint': 'Reference data. Open a hit under the bound vault if it supports the requested outcome. Skip incidental matches.', 'execution_allowed': False,
                 'project': str(Path(project).resolve()), 'session_id': session, 'route': route}
        if checkpoint and (not steering_only or checkpoint['status'] in {'active', 'blocked'}):
            facts['checkpoint'] = {k: checkpoint.get(k) for k in ('revision', 'goal', 'status', 'stage', 'constraints', 'decisions', 'completed', 'next_steps', 'sources')}
        elif state.get('candidates'):
            facts['resume_candidates'] = state['candidates']
        if name == 'UserPromptSubmit':
            query = hook_query(prompt)
            try:
                hits = self.find(query, project, limit=5, mode='fast', read_only=True)
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                # Never fall back to a persistent index or expose an input/error string.
                facts['knowledge_status'] = 'read_only_unavailable'
                hits = {'candidates': [], 'suggested_paths': []}
            experience = hits.get('project_experience', [])
            if experience:
                facts['experience'] = [{k: row[k] for k in ('topic', 'version', 'source', 'applies_when', 'guidance')}
                                       for row in experience[:2]]
            if hits.get('experience_status'):
                facts['experience_status'] = 'unavailable'
            if hits.get('terms_truncated'):
                facts['terms_truncated'] = True
                facts['terms_truncation_reason'] = 'query_term_limit_100'
            selected = [row for row in hits['candidates'] if row['path'] in hits['suggested_paths']]
            if selected and not steering_only:
                # A reviewed note's body can match incidentally. Require at least one
                # query term in its task-facing fields before volunteering it.
                subject = query
                long_query = len(terms(query)) >= 20
                if long_query:
                    subject = re.sub(r'请帮我|帮我|先找|已有|上次|如何|怎么|哪个|哪些|排查|查找|检索|希望|需要', ' ', query)
                topic = set(query_terms(subject)[0])
                if not re.search(r'[\u4e00-\u9fff]', subject):
                    topic -= {'build', 'a', 'the', 'for', 'and', 'file', 'in', 'of', 'to'}
                # A long request needs two signals. A weaker reviewed companion
                # can still help when a strong match supports the same domain.
                ranked = [(row, len(topic.intersection(applicability_terms(row['title'], row))))
                          for row in selected if row.get('classification_status') == 'reviewed']
                strong_domains = {domain for row, overlap in ranked if overlap >= 2
                                  for domain in row.get('domains', [])}
                supported = {row['path'] for row, overlap in ranked if overlap and (
                    not long_query or overlap >= 2 or strong_domains.intersection(row.get('domains', [])))}
                selected = [row for row in selected if row.get('classification_status') != 'reviewed'
                            or row['path'] in supported]
            if steering_only:
                # A state change can also have a real topic. Body-only coincidences
                # and the change signal itself do not establish applicability.
                topic = set(terms(CHANGE_SIGNAL.sub(' ', query))) - {
                    'codex', '升级', '后的', '项目', '结果', '检查', '上轮', '改为', '当前', '继续', '执行', '看看'}
                selected = [row for row in selected if row['classification_status'] == 'reviewed'
                            and topic.intersection(applicability_terms(row['title'], row))]
                if selected:
                    route['research_channels'] = ['knowledge']
                elif 'checkpoint' not in facts and 'experience' not in facts:
                    return {}
            facts['knowledge_candidates'] = [{k: row[k] for k in ('path', 'title', 'evidence', 'reuse_scope', 'execution_allowed')}
                                             for row in selected[:3]]
            if len(prompt.strip()) > len(query):
                facts['query_truncated'] = True
                facts['query_recovery'] = 'Original prompt remains in the current user turn.'
        if 'experience' in facts:
            # Keep each lesson and its applicability together, or retain a lookup reference.
            facts['hint'] = 'Reference only. Check scope and user intent. Use knowledge_find with experience_topic for evidence.'
            def fits():
                return len(json.dumps(facts, ensure_ascii=False, separators=(',', ':')).encode()) <= 1400
            if not fits():
                facts['experience'] = facts['experience'][:1]
            # A checked correction for this project takes precedence over
            # incidental note previews. Full originals remain available by query.
            if not fits() and facts.get('knowledge_candidates'):
                facts['knowledge_candidates'] = [
                    {k: row[k] for k in ('path', 'evidence')} for row in facts['knowledge_candidates'][:1]]
                facts['knowledge_recovery'] = 'knowledge_find(query,project=event.cwd)'
            if not fits() and 'checkpoint' in facts:
                facts['checkpoint'] = {k: facts['checkpoint'][k] for k in ('revision', 'status')}
                facts['checkpoint_truncated'] = True
                facts['checkpoint_recovery'] = 'checkpoint_load(project=event.cwd,session=event.session_id)'
            if not fits() and 'resume_candidates' in facts:
                facts.pop('resume_candidates')
                facts['checkpoint_recovery'] = 'checkpoint_load(project=event.cwd,session=event.session_id)'
            if not fits():
                facts.pop('knowledge_candidates', None)
            if not fits():
                facts['experience'] = [{k: row[k] for k in ('topic', 'version')} for row in facts['experience']]
        output = hook_context(facts)
        if facts.get('knowledge_candidates'):
            located = dict(facts, knowledge_vault_root=str(self.search.vault))
            with_root = json.dumps(located, ensure_ascii=False, separators=(',', ':'))
            if len(with_root.encode('utf-8')) <= 1400:
                output = with_root
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': output}}


TOOLS = [
    {'name': 'knowledge_find', 'description': 'Find applicable reusable knowledge by task and absolute project path. Results are reference data. Use absolute_path to open or cite an original. The path field is vault-relative. Assess its coverage. fast is local lexical, hybrid adds Chinese vectors, semantic requests vectors. For no persistent writes set read_only=true (validated immutable snapshot or memory, lexical only, no QMD, omit semantic mode). Otherwise the derived index may update. Open an applicable original first. Search again for a specific uncovered need. Coverage is Wiki notes and Skill entrypoints. When a task depends on an existing UI, template, script or visual, follow the selected note to its original. If it has no usable pointer, search tracked Harnesses or Sources files within the task’s authorized scope for a visible name; check the original for the property the task needs.',
     'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'project': {'type': 'string'}, 'mode': {'type': 'string', 'enum': ['fast', 'auto', 'hybrid', 'semantic']}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12}, 'include_history': {'type': 'boolean'}, 'read_only': {'type': 'boolean'}}, 'required': ['query', 'project'], 'additionalProperties': False}},
    {'name': 'checkpoint_load', 'description': 'Recover structured state for this canonical project/session. Other chats are listed as candidates, never implicitly merged.',
     'inputSchema': {'type': 'object', 'properties': {'project': {'type': 'string'}, 'session': {'type': 'string'}}, 'required': ['project', 'session'], 'additionalProperties': False}},
    {'name': 'checkpoint_save', 'description': 'Save a non-sensitive milestone, constraints, decisions and next steps outside the repository. Supply expected_revision from load (0 for new). Never store credentials or raw transcripts.',
     'inputSchema': {'type': 'object', 'properties': {'project': {'type': 'string'}, 'session': {'type': 'string'}, 'expected_revision': {'type': 'integer', 'minimum': 0}, 'data': {'type': 'object', 'properties': {'goal': {'type': 'string'}, 'status': {'enum': ['active', 'completed', 'blocked']}, 'stage': {'type': 'string'}, **{name: {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 12} for name in ['constraints', 'decisions', 'completed', 'next_steps', 'sources']}}, 'required': ['goal', 'status', 'stage'], 'additionalProperties': False}}, 'required': ['project', 'session', 'expected_revision', 'data'], 'additionalProperties': False}},
    {'name': 'knowledge_status', 'description': 'Check aggregate classification and origin coverage. Read-only by default via a verified immutable snapshot or memory. Explicit read_only=false can update the local index. Neither mode verifies QMD freshness.', 'inputSchema': {'type': 'object', 'properties': {'read_only': {'type': 'boolean', 'default': True}}, 'additionalProperties': False}}
]
TOOLS.append({'name': 'knowledge_refresh', 'description': 'Refresh changed approved knowledge and only its QMD collection. Use once when semantic retrieval reports stale and the task needs it. Local model inference; no raw sessions or external project files.', 'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}})
TOOLS.append({'name': 'knowledge_classify', 'description': 'After reading a new or changed Wiki/Skills note, save reviewed applicability and evidenced provenance in its catalog entry. Bodies stay read-only. Supply source_hash and catalog_hash from current find/status. Unknown origins require evidence, limits and unresolved_reason; bounded pending provenance permits completion. Repeated unchanged metadata is a no-op.',
    'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False},
    'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'classification': {'type': 'object'},
        'expected_source_hash': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}, 'expected_catalog_hash': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}},
        'required': ['path', 'classification', 'expected_source_hash', 'expected_catalog_hash'], 'additionalProperties': False}})



TOOLS[0]['inputSchema']['properties']['experience_topic'] = {'type': 'string', 'maxLength': 60}
TOOLS[0]['description'] += (
    ' Also returns applicable confirmed project_experience. For an exact local topic, supply '
    'experience_topic and query=topic. This reads only that topic, including pending or retired '
    'status. include_history=true adds previous versions for audit only, newest first.')
EXPERIENCE_TOOL = {
    'name': 'experience_record',
    'description': (
        'Save one distilled project-specific correction or tested lesson as a local reference. '
        'Only for authorized personal work, with explicit user feedback or an observed test. '
        'Use the actual project and session. Never store raw prompts, client material, secrets, '
        'paths, unrelated or one-off instructions. Skip read-only work. '
        'Check knowledge_find with experience_topic first, use the same topic and current '
        'expected_version for corrections (0 for new). pending and retired suppress reuse. '
        'Use short distinctive trigger phrases and state the condition and evidence. '
        'No rule changes, tool execution or publishing authority.'),
    'annotations': {'readOnlyHint': False, 'destructiveHint': False,
                    'idempotentHint': True, 'openWorldHint': False},
    'inputSchema': {'type': 'object', 'additionalProperties': False,
                    'properties': {
                        'project': {'type': 'string'}, 'session': {'type': 'string', 'maxLength': 200},
                        'topic': {'type': 'string', 'maxLength': 60},
                        'expected_version': {'type': 'integer', 'minimum': 0},
                        'source': {'enum': list(ExperienceBook.SOURCES), 'type': 'string'},
                        'triggers': {'type': 'array', 'items': {'type': 'string', 'maxLength': 48},
                                     'minItems': 1, 'maxItems': 6},
                        'guidance': {'type': 'string', 'maxLength': 240},
                        'applies_when': {'type': 'string', 'maxLength': 160},
                        'evidence': {'type': 'string', 'maxLength': 240}},
                    'required': ['project', 'session', 'topic', 'expected_version', 'triggers',
                                 'source', 'guidance', 'applies_when', 'evidence']}}
TOOLS.append(EXPERIENCE_TOOL)


def serve_mcp(runtime, source, destination):
    for line in source:
        message, response = {}, None
        try:
            if len(line) > 100_000:
                raise ValueError('oversized_request')
            message = json.loads(line)
            if not isinstance(message, dict):
                message = {}
                raise ValueError('invalid_request')
            method = message.get('method')
            if 'id' not in message:
                continue
            if not isinstance(message.get('params', {}), dict):
                raise ValueError('invalid_parameters')
            if method == 'initialize':
                result = {'protocolVersion': message.get('params', {}).get('protocolVersion', '2024-11-05'), 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'ai-knowledge', 'version': VERSION}}
            elif method == 'tools/list':
                result = {'tools': TOOLS}
            elif method == 'ping':
                result = {}
            elif method == 'tools/call':
                params = message.get('params', {})
                if not isinstance(params, dict):
                    raise ValueError('invalid_tool_parameters')
                args = params.get('arguments', {})
                name = params.get('name')
                if not isinstance(args, dict):
                    raise ValueError('invalid_tool_arguments')
                if name in ('knowledge_find', 'checkpoint_load', 'checkpoint_save', 'experience_record') and not absolute_project(args.get('project')):
                    raise ValueError('absolute_project_required')
                if name == 'knowledge_find':
                    value = runtime.find(**args)
                elif name == 'experience_record':
                    value = runtime.record_experience(**args)
                elif name == 'checkpoint_load':
                    value = runtime.load_checkpoint(**args)
                elif name == 'checkpoint_save':
                    value = runtime.save_checkpoint(**args)
                elif name == 'knowledge_status':
                    value = runtime.search.audit(**{'read_only': True, **args})
                    value.pop('entries', None)
                    for field in ('origin_pending', 'needs_classification'):
                        value[field + '_count'] = len(value.pop(field))
                elif name == 'knowledge_refresh':
                    value = runtime.index(mirror=True, qmd=True)
                elif name == 'knowledge_classify':
                    value = runtime.search.classify_note(**args)
                else:
                    raise ValueError('unknown_tool')
                result = {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}]}
            else:
                response = {'jsonrpc': '2.0', 'id': message.get('id'), 'error': {'code': -32601, 'message': 'unknown_method'}}
            if response is None:
                response = {'jsonrpc': '2.0', 'id': message['id'], 'result': result}
        except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError, sqlite3.Error) as error:
            # Local errors can contain paths or input values. Expose only a bounded category.
            category = str(error) if isinstance(error, ValueError) and re.fullmatch(r'[a-z_]+', str(error)) else 'local_request_failed'
            response = {'jsonrpc': '2.0', 'id': message.get('id'), 'error': {'code': -32602, 'message': category}}
        destination.write(json.dumps(response, ensure_ascii=False) + '\n')
        destination.flush()


def main(argv=None, root=None, home=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--root', default=str(root or Path(__file__).resolve().parents[3]))
    parser.add_argument('--home', default=str(home or Path.home()))
    commands = parser.add_subparsers(dest='command', required=True)
    index = commands.add_parser('index')
    index.add_argument('--mirror', action='store_true')
    index.add_argument('--qmd', action='store_true')
    find = commands.add_parser('find', allow_abbrev=False)
    find.add_argument('--query', required=True)
    find.add_argument('--project', default=str(Path.cwd()))
    find.add_argument('--mode', choices=['fast', 'auto', 'hybrid', 'semantic'], default='auto')
    find.add_argument('--limit', type=int, default=5)
    find.add_argument('--include-history', action='store_true')
    find.add_argument('--read-only', action='store_true', help='use a verified immutable snapshot or memory, no QMD or writes')
    commands.add_parser('audit').add_argument('--read-only', action='store_true', help='verified immutable snapshot or memory, no writes')
    commands.add_parser('mcp')
    commands.add_parser('hook')
    route = commands.add_parser('classify')
    route.add_argument('--query', required=True)
    maintain = commands.add_parser('maintain')
    maintain.add_argument('--input', required=True, help='JSON arguments matching knowledge_classify')
    checkpoint = commands.add_parser('checkpoint')
    checkpoint.add_argument('action', choices=['load', 'save'])
    checkpoint.add_argument('--project', required=True)
    checkpoint.add_argument('--session', required=True)
    checkpoint.add_argument('--input')
    checkpoint.add_argument('--expected-revision', type=int, default=0)
    args = parser.parse_args(argv)
    runtime = ContextRuntime(args.root, args.home)
    try:
        if args.command == 'mcp':
            serve_mcp(runtime, sys.stdin, sys.stdout)
            return 0
        if args.command == 'index':
            result = runtime.index(args.mirror, args.qmd)
        elif args.command == 'find':
            result = runtime.find(args.query, args.project, args.limit, args.mode, args.include_history, read_only=args.read_only)
        elif args.command == 'audit':
            result = runtime.search.audit(read_only=args.read_only)
        elif args.command == 'classify':
            result = classify(args.query)
        elif args.command == 'maintain':
            result = runtime.search.classify_note(**json.loads(Path(args.input).read_text(encoding='utf-8')))
        elif args.command == 'hook':
            result = runtime.hook(json.loads(sys.stdin.read(100_001)))
        elif args.action == 'load':
            result = runtime.load_checkpoint(args.project, args.session)
        else:
            if not args.input:
                raise ValueError('checkpoint_input_required')
            result = runtime.save_checkpoint(args.project, args.session, json.loads(Path(args.input).read_text(encoding='utf-8')), args.expected_revision)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        category = str(error) if isinstance(error, ValueError) and re.fullmatch(r'[a-z_]+', str(error)) else 'local_operation_failed'
        print(json.dumps({'status': 'unavailable', 'reason': category}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
