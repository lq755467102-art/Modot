// 管理单独安装的 Skill 和本机配置的外部 MCP，复用桌面 API 的操作回执。
// 主要引用方是 PluginManagementShell.tsx。
import {useEffect, useRef, useState} from 'react';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {api, APIError} from './client';
import {Dialog} from './Dialog';
import {UiIcon} from './UiIcon';
import {useUiLanguage} from './UiLanguage';

const skillsRoute = '/api/v2/skills';
const externalToolsRoute = '/api/v2/external-tools';
const skillsKey = ['managed-local-skills'] as const;
const externalToolsKey = ['configured-external-tools'] as const;
const skillArchiveLimit = 30 * 1024 * 1024;

type LocalSkill = {name: string; desc: string; level: string; dir: string; source: string | null};
type SkillDetail = {body: string; files: string[]; truncated?: boolean};
type ExternalServer = {
  name: string; target: string; transport: 'http' | 'stdio'; disabled: boolean;
  allow: string[]; deny: string[]; approval: string; budget: number;
};
type ExternalTool = {name: string; desc: string; denied: boolean; need_approval: boolean};
type Feedback = {kind: 'success' | 'error'; text: string};

function errorText(error: unknown, fallback: string) {
  return error instanceof Error && error.message ? error.message : fallback;
}

function readArchive(file: File, onError: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1]);
    reader.onerror = reader.onabort = () => reject(Error(onError));
    reader.readAsDataURL(file);
  });
}

function SkillDetails({skill, onClose, onRemoved, onChanged}: {
  skill: LocalSkill; onClose: () => void; onRemoved: () => void; onChanged: () => void;
}) {
  const {t} = useUiLanguage();
  const [confirming, setConfirming] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState('');
  const detail = useQuery({
    queryKey: ['managed-local-skill', skill.name, skill.source],
    queryFn: () => api<SkillDetail>(skillsRoute + '/' + encodeURIComponent(skill.name) +
      (skill.source ? '?' + new URLSearchParams({source: skill.source}) : '')),
    retry: false,
  });
  const changed = detail.error instanceof APIError && detail.error.code === 'skill_changed';
  const close = () => {if (!removing) onClose();};
  async function remove() {
    if (removing || !skill.source) return;
    setRemoving(true);
    setRemoveError('');
    try {
      await api(skillsRoute + '/remove', {name: skill.name, source: skill.source, confirm: true});
      onRemoved();
    } catch (error) {
      setRemoveError(errorText(error, t('无法卸载技能。')));
      setRemoving(false);
    }
  }

  return <div className="modal-backdrop" onClick={close}>
    <Dialog className="catalog-skill-dialog" label={t('技能详情 · {name}', {name: skill.name})} onClose={close}>
      <header className="catalog-actions"><h2>{skill.name}</h2>
        <button type="button" onClick={close} disabled={removing}>{t('关闭')}</button>
      </header>
      <small>{t(skill.level === '用户' ? '个人技能' : '项目技能')}</small>
      <p><code>{skill.dir}</code></p>
      {detail.isPending && <p role="status">{t('正在读取技能正文…')}</p>}
      {detail.isError && <p role="alert">{errorText(detail.error, t('无法读取技能正文。'))}
        {' '}<button type="button" onClick={changed ? onChanged : () => void detail.refetch()}>
          {t(changed ? '刷新技能列表' : '重试')}
        </button>
      </p>}
      {detail.data && !detail.isError && <>
        {detail.data.body ? <pre className="catalog-draft">{detail.data.body}</pre> : <p>{t('这份技能没有正文。')}</p>}
        {detail.data.truncated && <p>{t('这里只展示正文的开头。')}</p>}
        {!!detail.data.files.length && <><h3>{t('附带文件')}</h3><ul>
          {detail.data.files.map(file => <li key={file}><code>{file}</code></li>)}
        </ul></>}
      </>}
      {confirming ? <section className="catalog-uninstall-confirm" aria-label={t('确认卸载')}>
        <p>{t('卸载「{name}」会删除上方所示的技能目录及其中的文件。', {name: skill.name})}</p>
        <div className="catalog-actions">
          <button type="button" onClick={() => void remove()} disabled={removing || changed}>
            {t(removing ? '正在卸载…' : '确认卸载')}
          </button>
          <button type="button" disabled={removing} onClick={() => {setConfirming(false);setRemoveError('');}}>{t('取消')}</button>
        </div>
        {removeError && <p role="alert">{removeError}</p>}
      </section> : <button type="button" disabled={!skill.source || changed} onClick={() => setConfirming(true)}>{t('卸载技能')}</button>}
    </Dialog>
  </div>;
}

function LocalSkills({active}: {active: boolean}) {
  const {t} = useUiLanguage();
  const query = useQueryClient();
  const [selected, setSelected] = useState<LocalSkill>();
  const [feedback, setFeedback] = useState<Feedback[]>([]);
  const [installing, setInstalling] = useState('');
  const installInProgress = useRef(false);
  useEffect(() => {if (!active) setSelected(undefined);}, [active]);
  const list = useQuery({
    queryKey: skillsKey,
    queryFn: () => api<{skills: LocalSkill[]}>(skillsRoute),
    enabled: active, retry: false,
  });
  const refresh = () => Promise.all([
    query.invalidateQueries({queryKey: skillsKey}),
    query.invalidateQueries({queryKey: ['manual-skills']}),
  ]);
  async function install(files: File[]) {
    if (!files.length || installInProgress.current) return;
    installInProgress.current = true;
    setFeedback([]);
    let installed = false;
    try {
      for (const file of files) {
        setInstalling(file.name);
        let outcome: Feedback;
        try {
          if (!/\.(zip|skill)$/i.test(file.name)) throw Error(t('请选用 .zip 或 .skill 技能包。'));
          if (file.size > skillArchiveLimit) throw Error(t('技能包上限为 30 MiB。'));
          const data = await readArchive(file, t('无法读取技能包。'));
          const result = await api<{name: string; count: number}>(skillsRoute + '/install', {data, level: 'user'});
          outcome = {kind: 'success', text: t('已导入「{name}」，从下一轮起可用。', {name: result.name})};
          installed = true;
        } catch (error) {
          outcome = {kind: 'error', text: t('未导入「{name}」。{error}', {
            name: file.name, error: errorText(error, t('无法导入技能包。')),
          })};
        }
        setFeedback(previous => [...previous, outcome]);
      }
      if (installed) await refresh();
    } finally {
      installInProgress.current = false;
      setInstalling('');
    }
  }
  function removed(skill: LocalSkill) {
    setSelected(undefined);
    setFeedback([{kind: 'success', text: t('已卸载「{name}」。', {name: skill.name})}]);
    void refresh();
  }

  return <section className="catalog-tools-list" hidden={!active}>
    <div className="catalog-import-zone"
      onDragOver={event => {if (event.dataTransfer.types.includes('Files')) event.preventDefault();}}
      onDrop={event => {event.preventDefault();void install(Array.from(event.dataTransfer.files));}}>
      <label>
        {t('导入技能包')}
        <input type="file" aria-label={t('导入技能包')} accept=".zip,.skill" multiple disabled={!!installing}
          onChange={event => {const files = Array.from(event.target.files ?? []);event.target.value = '';void install(files);}}/>
      </label>
      <small>{t('选取或拖入含 SKILL.md 的 .zip 或 .skill 包，安装到个人技能。')}</small>
    </div>
    {installing && <p role="status">{t('正在导入 {name}…', {name: installing})}</p>}
    {feedback.map((item, index) => <p key={index} role={item.kind === 'error' ? 'alert' : 'status'}>{item.text}</p>)}
    {list.isPending && <p role="status">{t('正在读取技能…')}</p>}
    {list.isError && <p role="alert">{errorText(list.error, t('无法读取技能列表。'))}
      {' '}<button type="button" onClick={() => void list.refetch()}>{t('重试')}</button>
    </p>}
    {list.data && !list.isError && <>
      {!list.data.skills.length && <p>{t('当前没有已安装的本地技能。')}</p>}
      <div className="catalog-grid">{list.data.skills.map(skill => <button key={skill.name} type="button"
        className="catalog-row" data-local-skill={skill.name} disabled={list.isFetching} onClick={() => setSelected(skill)}>
        <span className="catalog-icon"><UiIcon name="model"/></span>
        <span className="catalog-row-copy"><strong>{skill.name}</strong>{skill.desc && <span>{skill.desc}</span>}
          <small>{t(skill.level === '用户' ? '个人技能' : '项目技能')}</small>
        </span>
        <UiIcon name="forward"/>
      </button>)}</div>
    </>}
    {active && selected && <SkillDetails key={selected.source ?? selected.name} skill={selected} onClose={() => setSelected(undefined)}
      onRemoved={() => removed(selected)} onChanged={() => {setSelected(undefined);void refresh();}}/>}
  </section>;
}

function ServerDetails({server}: {server: ExternalServer}) {
  const {t} = useUiLanguage();
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState('');
  const [tools, setTools] = useState<ExternalTool[]>();
  async function probe() {
    if (probing) return;
    setProbing(true);
    setProbeError('');
    setTools(undefined);
    try {
      const result = await api<{ok: boolean; error?: string; tools?: ExternalTool[]}>(
        externalToolsRoute + '/' + encodeURIComponent(server.name) + '/probe',
      );
      if (!result.ok) throw Error(result.error || t('无法连接外部工具。'));
      setTools(result.tools ?? []);
    } catch (error) {
      setProbeError(errorText(error, t('无法连接外部工具。')));
    } finally {
      setProbing(false);
    }
  }

  return <div className="catalog-external-details">
    <dl>
      <dt>{t('连接方式')}</dt><dd>{server.transport === 'http' ? 'HTTP' : t('本地进程')}</dd>
      <dt>{t('目标')}</dt><dd><code>{server.target}</code></dd>
      <dt>{t('默认审批')}</dt><dd>{t(server.approval === 'auto' ? '免审批' : '请求批准')}</dd>
      <dt>{t('输出上限')}</dt><dd>{server.budget} token</dd>
      {!!server.allow.length && <><dt>{t('放行工具')}</dt><dd>{server.allow.join('、')}</dd></>}
      {!!server.deny.length && <><dt>{t('禁用工具')}</dt><dd>{server.deny.join('、')}</dd></>}
    </dl>
    <button type="button" data-probe-mcp onClick={() => void probe()} disabled={probing}>
      {t(probing ? '正在连接…' : '查看工具')}
    </button>
    {probeError && <p role="alert">{probeError}</p>}
    {tools && (tools.length ? <ul className="catalog-external-tool-list">
      {tools.map(tool => <li key={tool.name}>
        <strong>{tool.name}</strong> <small>{t(tool.denied ? '不注册' : tool.need_approval ? '请求批准' : '免审批')}</small>
        {tool.desc && <p>{tool.desc}</p>}
      </li>)}
    </ul> : <p role="status">{t('已连接，工具清单为空。')}</p>)}
  </div>;
}

function ExternalTools({active}: {active: boolean}) {
  const {t} = useUiLanguage();
  const [selected, setSelected] = useState('');
  const list = useQuery({
    queryKey: externalToolsKey,
    queryFn: () => api<{servers: ExternalServer[]; config: string}>(externalToolsRoute),
    enabled: active, retry: false,
  });
  return <section className="catalog-tools-list" hidden={!active}>
    {list.isPending && <p role="status">{t('正在读取外部工具配置…')}</p>}
    {list.isError && <p role="alert">{errorText(list.error, t('无法读取外部工具配置。'))}
      {' '}<button type="button" onClick={() => void list.refetch()}>{t('重试')}</button>
    </p>}
    {list.data && !list.isError && <>
      <p className="catalog-note">{t('配置文件')} <code>{list.data.config}</code></p>
      {!list.data.servers.length && <p>{t('当前没有配置外部工具。')}</p>}
      {list.data.servers.map(server => <article className="catalog-external-server" key={server.name}>
        <button type="button" className="catalog-row" data-external-server={server.name}
          aria-expanded={selected === server.name} onClick={() => setSelected(selected === server.name ? '' : server.name)}>
          <span className="catalog-icon"><UiIcon name="extensions"/></span>
          <span className="catalog-row-copy"><strong>{server.name}</strong>
            <small>{t(server.disabled ? '已停用' : '已配置')}</small>
          </span><UiIcon name="forward"/>
        </button>
        {selected === server.name && <ServerDetails server={server}/>}
      </article>)}
    </>}
  </section>;
}

export function SkillToolsPane({active}: {active: boolean}) {
  const {t} = useUiLanguage();
  const [section, setSection] = useState<'skills' | 'external'>('skills');
  return <div className="skill-tools-pane">
    <nav className="catalog-segments" aria-label={t('技能导入与外部工具')}>
      <button type="button" data-tools-section="skills" aria-pressed={section === 'skills'} onClick={() => setSection('skills')}>{t('技能')}</button>
      <button type="button" data-tools-section="external" aria-pressed={section === 'external'} onClick={() => setSection('external')}>{t('外部工具')}</button>
    </nav>
    <LocalSkills active={active && section === 'skills'}/>
    <ExternalTools active={active && section === 'external'}/>
  </div>;
}
