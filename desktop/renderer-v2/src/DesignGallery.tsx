// 设计系统实时验收台（隐藏路由 #/design-gallery）：用于按亮色/暗色/高对比及紧凑密度核验全部 Token 与基础组件。
import { useState } from "react";
import { ModotBrandMark } from "./ModotBrandMark";
import {
  Badge,
  Button,
  EmptyState,
  InlineAlert,
  Input,
  Kbd,
  ListRow,
  Menu,
  MenuItem,
  MenuSeparator,
  SegmentedControl,
  Skeleton,
  Tabs,
  Textarea,
  ToastViewport,
  Tooltip,
  UiDialog,
  UiIcon,
  type ToastMessage,
  type UiIconName,
} from "./ui";
import "./design-gallery.css";

const sampleIcons: readonly UiIconName[] = [
  "compose", "code", "atlas", "calendar", "memory", "extensions", "gear", "search",
  "terminal", "branch", "folder", "folder-open", "shield", "model", "send", "stop",
  "reload", "check", "chevron-down", "chevron-right", "alert", "sparkles", "command", "copy",
];

const colorSwatches = [
  { name: "Canvas 底色", token: "--bg-canvas" },
  { name: "Sidebar 侧栏", token: "--bg-sidebar" },
  { name: "Surface 卡片", token: "--bg-surface" },
  { name: "Hover 悬停", token: "--bg-hover" },
  { name: "Accent 亮橙", token: "--accent" },
  { name: "Accent 浅底", token: "--accent-subtle" },
  { name: "Live 薄荷绿", token: "--success" },
  { name: "Danger 深酒红", token: "--danger" },
  { name: "Warning 琥珀", token: "--warning" },
  { name: "Info 薰衣草紫", token: "--info" },
] as const;

export default function DesignGallery({ onExit }: { onExit: () => void }) {
  const [theme, setTheme] = useState<"light" | "dark" | "contrast">(
    () => (document.documentElement.dataset.theme as "light" | "dark" | "contrast") || "dark",
  );
  const [density, setDensity] = useState<"comfortable" | "compact">(
    () => (document.documentElement.dataset.density === "compact" ? "compact" : "comfortable"),
  );
  const [viewMode, setViewMode] = useState<"arch" | "logic" | "vibe">("arch");
  const [activeTab, setActiveTab] = useState<"overview" | "nodes" | "alerts">("overview");
  const [selectedRow, setSelectedRow] = useState("tokens");
  const [dialogOpen, setDialogOpen] = useState(false);
  const [loadingBtn, setLoadingBtn] = useState(false);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  function switchTheme(next: "light" | "dark" | "contrast") {
    setTheme(next);
    document.documentElement.dataset.theme = next;
    window.workbench?.chromeTheme?.(next).catch(() => {});
  }

  function switchDensity(next: "comfortable" | "compact") {
    setDensity(next);
    document.documentElement.dataset.density = next;
  }

  function pushToast(tone: NonNullable<ToastMessage["tone"]>, title: string, description: string) {
    const id = String(Date.now()) + Math.random().toString(16).slice(2, 6);
    setToasts(old => [...old.slice(-2), { id, tone, title, description }]);
  }

  return (
    <div className="design-gallery" data-design-gallery="true">
      <header className="design-gallery-header">
        <div className="design-gallery-brand">
          <span className="design-gallery-brand-mark"><ModotBrandMark /></span>
          <h1>Modot Design System · P1 验收台</h1>
          <Badge tone="success" live>Noto Sans SC + Inter</Badge>
        </div>
        <div className="design-gallery-controls">
          <SegmentedControl
            ariaLabel="切换主题"
            value={theme}
            onChange={switchTheme}
            options={[
              { value: "light", label: "浅色", icon: "sun" },
              { value: "dark", label: "深色", icon: "moon" },
              { value: "contrast", label: "高对比", icon: "contrast" },
            ]}
          />
          <SegmentedControl
            ariaLabel="切换密度"
            value={density}
            onChange={switchDensity}
            options={[
              { value: "comfortable", label: "舒适" },
              { value: "compact", label: "紧凑" },
            ]}
          />
          <Button variant="secondary" size="sm" icon="back" onClick={onExit}>返回 Modot</Button>
        </div>
      </header>

      <main className="design-gallery-body">
        <div className="design-gallery-inner">
          <section className="design-gallery-section">
            <div className="design-gallery-section-head">
              <h2>1. 语义色板（亮橙主色 + Mauve 灰 + 深酒红危险 + 薄荷绿在线）</h2>
              <span>100% 语义 Token 驱动 · 0 硬编码业务色</span>
            </div>
            <div className="design-gallery-swatches">
              {colorSwatches.map(item => (
                <div key={item.token} className="design-gallery-swatch">
                  <div className="design-gallery-swatch-chip" style={{ background: `var(${item.token})` }} />
                  <strong>{item.name}</strong>
                  <code>{item.token}</code>
                </div>
              ))}
            </div>
          </section>

          <section className="design-gallery-section">
            <div className="design-gallery-section-head">
              <h2>2. 字体与 7 档字号阶梯（Noto Sans SC Variable + Inter Variable）</h2>
              <span>等宽数字 1,169 / 17,045 · 100.0%</span>
            </div>
            <div>
              {([
                ["--text-2xl", "24px · 欢迎页与大标题 · Modot Studio 2026"],
                ["--text-xl", "20px · 页面主标题 · 架构与会话工作台"],
                ["--text-lg", "16px · 面板与卡片标题 · 核心主干与执行流"],
                ["--text-md", "14px · 对话阅读正文 · 中文正文与代码混排清晰利落，123,456.78"],
                ["--text-sm", "13px · UI 基准控件 · 列表项、按钮与输入框默认字号"],
                ["--text-xs", "12px · 次要元信息 · 2026-12-10 15:50 · 880 个文件"],
                ["--text-2xs", "11px · 徽标与快捷键提示 · CTRL+K"],
              ] as const).map(([tok, sample]) => (
                <div key={tok} className="design-gallery-type-row">
                  <code>{tok}</code>
                  <span style={{ fontSize: `var(${tok})`, fontWeight: tok.includes("xl") || tok.includes("lg") ? 600 : 400 }}>
                    {sample}
                  </span>
                </div>
              ))}
            </div>
          </section>

          <section className="design-gallery-section">
            <div className="design-gallery-section-head">
              <h2>3. 按钮、输入、分段控件、标签页与徽标</h2>
              <span>同屏仅 1 处实心亮橙主动作 · 内外圆角嵌套对齐</span>
            </div>
            <div className="design-gallery-row">
              <Button variant="primary" icon="send" onClick={() => pushToast("success", "已发送指令", "执行核心已接管并进入流式输出。")}>
                发送任务
              </Button>
              <Button variant="secondary" icon="reload" loading={loadingBtn} onClick={() => {
                setLoadingBtn(true);
                window.setTimeout(() => setLoadingBtn(false), 1200);
              }}>
                刷新图谱
              </Button>
              <Button variant="ghost" icon="settings">常规设置</Button>
              <Button variant="danger" icon="alert" onClick={() => setDialogOpen(true)}>删除会话</Button>
              <Tooltip content="打开命令面板" shortcut="Ctrl+K">
                <Button variant="icon" icon="command" aria-label="命令面板" />
              </Tooltip>
              <Button variant="secondary" size="sm">紧凑 24px</Button>
              <Button variant="secondary" size="lg">强调 32px</Button>
            </div>

            <div className="design-gallery-row">
              <SegmentedControl
                ariaLabel="图谱视角"
                value={viewMode}
                onChange={setViewMode}
                options={[
                  { value: "arch", label: "架构总览", icon: "atlas" },
                  { value: "logic", label: "逻辑推演", icon: "activity" },
                  { value: "vibe", label: "Vibe 走向", icon: "sparkles" },
                ]}
              />
              <Badge tone="success" live>运行中 · 副核心在线</Badge>
              <Badge tone="accent" icon="sparkles">已选 14 个板块</Badge>
              <Badge tone="warning" icon="alert">边界提醒 1</Badge>
              <Badge tone="danger" icon="x-circle">校验失败</Badge>
              <Badge tone="info">只读证据</Badge>
              <Kbd>Ctrl</Kbd>
              <Kbd>K</Kbd>
            </div>

            <Tabs
              ariaLabel="检查器页签"
              activeId={activeTab}
              onChange={setActiveTab}
              items={[
                { id: "overview", label: "节点与源码", icon: "code", badge: <Badge>11</Badge> },
                { id: "nodes", label: "认知与入口", icon: "atlas", badge: <Badge tone="accent">4D</Badge> },
                { id: "alerts", label: "一致性告警", icon: "alert", badge: <Badge tone="warning">1</Badge> },
              ]}
            />

            <div className="design-gallery-grid-2">
              <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
                <Input leadingIcon="search" placeholder="搜索板块、文件或符号…" trailing={<Kbd>Ctrl+P</Kbd>} />
                <Input leadingIcon="alert" invalid defaultValue="无效的 API 端点格式" />
                <Textarea placeholder="输入要委托给 Agent 的任务目标…" rows={3} />
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
                <InlineAlert
                  tone="danger"
                  title="白话解读生成失败"
                  description="上游模型接口返回 429 限流，已保留上一次可验证快照，不会打断当前操作。"
                  action={<Button variant="secondary" size="sm" icon="reload" onClick={() => pushToast("info", "正在重试白话解读", "副核心已重新排队。")}>重试</Button>}
                />
                <InlineAlert
                  tone="success"
                  title="全仓 4 层架构注解已同步"
                  description="17,045 项实体与关系均为最新状态，点击刷新即可查看完整中文解读。"
                />
              </div>
            </div>
          </section>

          <section className="design-gallery-section">
            <div className="design-gallery-section-head">
              <h2>4. 菜单、列表行、骨架屏与空状态</h2>
              <span>统一 2px 亮橙选中竖条与 4px 网格</span>
            </div>
            <div className="design-gallery-grid-2">
              <Menu ariaLabel="示例菜单">
                <MenuItem icon="compose" shortcut="Ctrl+N" onSelect={() => pushToast("accent", "新建对话", "已准备空白会话。")}>新建对话</MenuItem>
                <MenuItem icon="atlas" selected onSelect={() => {}}>在图谱中定位</MenuItem>
                <MenuItem icon="copy" shortcut="Ctrl+C" onSelect={() => pushToast("success", "已复制路径", "desktop/renderer-v2/src/ui/")}>复制相对路径</MenuItem>
                <MenuSeparator />
                <MenuItem icon="close" tone="danger" onSelect={() => setDialogOpen(true)}>删除并归档…</MenuItem>
              </Menu>

              <div className="design-gallery-list-box">
                <ListRow icon="folder-open" selected={selectedRow === "tokens"} meta="77 tokens" onClick={() => setSelectedRow("tokens")}>styles / tokens.css</ListRow>
                <ListRow icon="code" depth={1} selected={selectedRow === "ui"} meta="12 组件" onClick={() => setSelectedRow("ui")}>ui / primitives.css</ListRow>
                <ListRow icon="atlas" depth={1} selected={selectedRow === "atlas"} meta="4D 图谱" onClick={() => setSelectedRow("atlas")}>atlas-ui / viewer.css</ListRow>
                <div style={{ padding: "var(--space-2)", display: "flex", flexDirection: "column", gap: "var(--space-1_5)" }}>
                  <Skeleton width="62%" height={12} />
                  <Skeleton width="90%" height={12} />
                </div>
              </div>
            </div>

            <EmptyState
              icon="atlas"
              title="请先选择一个项目或会话"
              description="图谱需要绑定项目代码目录才能渲染 4D 架构视图；选择后将自动加载本地共享图谱快照。"
              actions={
                <>
                  <Button variant="primary" icon="folder-open" onClick={() => pushToast("accent", "打开项目选择", "已准备项目列表。")}>选择项目</Button>
                  <Button variant="secondary" onClick={() => setDialogOpen(true)}>预览对话框</Button>
                </>
              }
            />
          </section>

          <section className="design-gallery-section">
            <div className="design-gallery-section-head">
              <h2>5. Lucide 图标矩阵（统一 16–20px 几何描边，0 手绘路径）</h2>
              <span>共封装 60+ 语义图标名 · 0 处 Unicode 符号充当图标</span>
            </div>
            <div className="design-gallery-icons">
              {sampleIcons.map(name => (
                <div key={name} className="design-gallery-icon-tile">
                  <UiIcon name={name} size="xl" />
                  <span>{name}</span>
                </div>
              ))}
            </div>
          </section>
        </div>
      </main>

      <UiDialog
        open={dialogOpen}
        title="确认删除该会话？"
        onClose={() => setDialogOpen(false)}
        footer={
          <>
            <Button variant="secondary" onClick={() => setDialogOpen(false)}>取消</Button>
            <Button variant="danger" icon="alert" onClick={() => {
              setDialogOpen(false);
              pushToast("danger", "示例危险操作已确认", "仅验收台演示，未修改真实数据。");
            }}>确认删除</Button>
          </>
        }
      >
        <p style={{ margin: 0 }}>删除操作使用深酒红（<code>--danger</code>）并强制配告警图标，与亮橙主强调色彻底区分，避免误操作。</p>
      </UiDialog>

      <ToastViewport toasts={toasts} onDismiss={id => setToasts(old => old.filter(t => t.id !== id))} />
    </div>
  );
}
