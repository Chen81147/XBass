import { useEffect, useRef, useState } from "react";
import { BrandAppIcon } from "./branding";
import { STEM_COLORS } from "./StemMixer";
import {
  CHANGELOG,
  findRelease,
  normalizeVersion,
  type ChangelogRelease,
} from "./changelog";
import {
  SHORTCUT_DEFS,
  bindingFromKeyboardEvent,
  formatShortcut,
  isModifierKey,
  validateShortcutBinding,
  type ShortcutAction,
  type ShortcutMap,
} from "./shortcuts";

export type AppPreferences = {
  restoreLastProject: boolean;
  completionSound: boolean;
};

export const DEFAULT_APP_PREFS: AppPreferences = {
  restoreLastProject: true,
  completionSound: true,
};

export type StemPreviewOption = {
  name: string;
  label: string;
};

export type StemPreviewConfig = {
  stems: StemPreviewOption[];
  hidden: string[];
  summary: string;
  mixerVisible: boolean;
  originalKeyNote?: string | null;
  onToggleMixer: (visible: boolean) => void;
  onToggleStem: (name: string) => void;
  onShowAll: () => void;
  onHideAll: () => void;
};

type PreferenceProps = {
  prefs: AppPreferences;
  shortcuts: ShortcutMap;
  stemPreview: StemPreviewConfig;
  staveMode: "scoreTab" | "tab";
  onChangeStaveMode: (mode: "scoreTab" | "tab") => void;
  onChangePrefs: (patch: Partial<AppPreferences>) => void;
  onChangeShortcut: (action: ShortcutAction, binding: string) => void;
  onResetShortcut: (action: ShortcutAction) => void;
  onReset: () => void;
  onClose: () => void;
};

type HealthInfo = {
  version?: string;
  packaged?: boolean;
  os?: string;
  device?: string;
  setupReady?: boolean;
  home?: string;
  root?: string;
  dataDir?: string;
  logsDir?: string;
};

type PrefsTab = "about" | "changelog" | "prefs";

type DirKind = "data" | "logs";

function GiteeMark() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M11.984 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0a12 12 0 0 0-.016 0zm6.09 5.333c.328 0 .593.266.592.593v1.482a.594.594 0 0 1-.593.592H9.777c-.982 0-1.778.796-1.778 1.778v5.63c0 .327.266.592.593.592h5.63c.982 0 1.778-.796 1.778-1.778v-.296a.593.593 0 0 0-.592-.593h-4.15a.592.592 0 0 1-.592-.592v-1.482a.593.593 0 0 1 .593-.592h6.815c.327 0 .593.265.593.592v3.408a4 4 0 0 1-4 4H5.926a.593.593 0 0 1-.593-.593V9.778a4.444 4.444 0 0 1 4.445-4.444h8.296Z" />
    </svg>
  );
}

function GitHubMark() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" />
    </svg>
  );
}

const REPO_LINKS = [
  {
    name: "GitHub",
    detail: "github.com/Chen81147/XBass",
    href: "https://github.com/Chen81147/XBass",
    icon: <GitHubMark />,
  },
  {
    name: "Gitee 码云",
    detail: "gitee.com/kevin95/xbass",
    href: "https://gitee.com/kevin95/xbass",
    icon: <GiteeMark />,
  },
];

const TABS: { id: PrefsTab; label: string }[] = [
  { id: "prefs", label: "全局设置" },
  { id: "changelog", label: "更新日志" },
  { id: "about", label: "关于" },
];

function formatVersion(version: string): string {
  return `v${normalizeVersion(version)}`;
}

function joinPath(base: string, ...parts: string[]): string {
  const sep = base.includes("\\") ? "\\" : "/";
  return [base.replace(/[\\/]+$/, ""), ...parts].join(sep);
}

function renderInline(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return <strong key={index}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    return part;
  });
}

function PrefSwitch({
  checked,
  label,
  onChange,
}: {
  checked: boolean;
  label: string;
  onChange: (value: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className={`prefs-switch ${checked ? "is-on" : ""}`}
      onClick={() => onChange(!checked)}
    >
      <i aria-hidden="true" />
    </button>
  );
}

export default function PreferencesModal({
  prefs,
  shortcuts,
  stemPreview,
  staveMode,
  onChangeStaveMode,
  onChangePrefs,
  onChangeShortcut,
  onResetShortcut,
  onReset,
  onClose,
}: PreferenceProps) {
  const [tab, setTab] = useState<PrefsTab>("prefs");
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthError, setHealthError] = useState(false);
  const [selectedVersion, setSelectedVersion] = useState(
    () => CHANGELOG[0]?.version ?? "",
  );
  const [resetDone, setResetDone] = useState(false);
  const [recording, setRecording] = useState<ShortcutAction | null>(null);
  const [shortcutError, setShortcutError] = useState<string | null>(null);
  const [openDirBusy, setOpenDirBusy] = useState<DirKind | null>(null);
  const [dirError, setDirError] = useState<{ kind: DirKind; message: string } | null>(
    null,
  );
  const [iconRefreshing, setIconRefreshing] = useState(false);
  const [iconRefreshed, setIconRefreshed] = useState(false);
  const [iconError, setIconError] = useState<string | null>(null);
  const iconDoneTimer = useRef<number | null>(null);
  const [stemMenuOpen, setStemMenuOpen] = useState(false);
  const stemMenuRef = useRef<HTMLDivElement | null>(null);
  const resetTimer = useRef<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setHealthError(false);
    void (async () => {
      try {
        const res = await fetch("/api/health", { cache: "no-store" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = (await res.json()) as HealthInfo;
        if (!cancelled) setHealth(data);
      } catch {
        if (!cancelled) setHealthError(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!health?.version) return;
    const match = findRelease(health.version);
    if (match) setSelectedVersion(match.version);
  }, [health?.version]);

  useEffect(() => {
    if (tab !== "prefs") {
      setRecording(null);
      setShortcutError(null);
      setStemMenuOpen(false);
    }
  }, [tab]);

  useEffect(() => {
    if (!stemMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!stemMenuRef.current?.contains(event.target as Node)) {
        setStemMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [stemMenuOpen]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (recording) {
        event.preventDefault();
        event.stopPropagation();
        if (event.key === "Escape") {
          setRecording(null);
          setShortcutError(null);
          return;
        }
        if (event.repeat || event.isComposing || isModifierKey(event.key)) return;
        const binding = bindingFromKeyboardEvent(event);
        if (!binding) return;
        const invalid = validateShortcutBinding(binding);
        if (invalid) {
          setShortcutError(invalid);
          return;
        }
        const conflict = SHORTCUT_DEFS.find(
          (def) => def.id !== recording && shortcuts[def.id] === binding,
        );
        if (conflict) {
          setShortcutError(
            `「${formatShortcut(binding)}」已被「${conflict.label}」使用，请换一个`,
          );
          return;
        }
        onChangeShortcut(recording, binding);
        setRecording(null);
        setShortcutError(null);
        return;
      }
      if (event.key === "Escape" && stemMenuOpen) {
        event.preventDefault();
        setStemMenuOpen(false);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [onChangeShortcut, onClose, recording, shortcuts, stemMenuOpen]);

  useEffect(
    () => () => {
      if (resetTimer.current !== null) window.clearTimeout(resetTimer.current);
      if (iconDoneTimer.current !== null) window.clearTimeout(iconDoneTimer.current);
    },
    [],
  );

  const currentRelease: ChangelogRelease | undefined =
    findRelease(health?.version) ?? CHANGELOG[0];
  const displayVersion = health?.version ?? currentRelease?.version ?? "—";
  const currentVersion = normalizeVersion(health?.version);
  const selectedRelease =
    CHANGELOG.find((release) => release.version === selectedVersion) ??
    CHANGELOG[0];
  const baseDir = health?.dataDir || health?.home || health?.root || "";
  const dataDir =
    health?.dataDir || (baseDir ? joinPath(baseDir, "data") : "—");
  const logsDir =
    health?.logsDir ||
    (health?.home
      ? joinPath(health.home, "logs")
      : health?.root
        ? joinPath(health.root, "scripts", "logs")
        : "—");

  const handleReset = () => {
    onReset();
    setRecording(null);
    setShortcutError(null);
    setResetDone(true);
    if (resetTimer.current !== null) window.clearTimeout(resetTimer.current);
    resetTimer.current = window.setTimeout(() => setResetDone(false), 1800);
  };

  const handleRefreshIcon = async () => {
    if (iconRefreshing) return;
    setIconRefreshing(true);
    setIconRefreshed(false);
    setIconError(null);
    try {
      const res = await fetch("/api/system/refresh-icon-cache", { method: "POST" });
      if (!res.ok) {
        const data = (await res.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(data?.detail || `HTTP ${res.status}`);
      }
      setIconRefreshed(true);
      if (iconDoneTimer.current !== null) window.clearTimeout(iconDoneTimer.current);
      iconDoneTimer.current = window.setTimeout(() => setIconRefreshed(false), 2000);
    } catch (err) {
      setIconError(err instanceof Error ? err.message : String(err));
    } finally {
      setIconRefreshing(false);
    }
  };

  const handleOpenDir = async (kind: DirKind) => {
    if (openDirBusy) return;
    setOpenDirBusy(kind);
    setDirError(null);
    try {
      const res = await fetch(`/api/reveal/${kind}`, { method: "POST" });
      if (!res.ok) {
        const data = (await res.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(data?.detail || `HTTP ${res.status}`);
      }
    } catch (err) {
      setDirError({
        kind,
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setOpenDirBusy(null);
    }
  };

  return (
    <div
      className="log-modal prefs-modal"
      role="dialog"
      aria-modal="true"
      aria-label="首选项"
      onClick={onClose}
    >
      <div className="log-modal-card prefs-card" onClick={(event) => event.stopPropagation()}>
        <header className="prefs-head">
          <h2>首选项</h2>
          <button
            type="button"
            className="prefs-close"
            onClick={onClose}
            aria-label="关闭"
            title="关闭"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </header>

        <nav className="prefs-tabs" role="tablist" aria-label="首选项分类">
          {TABS.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              className={tab === item.id ? "active" : ""}
              onClick={() => setTab(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>

        <div className="prefs-body" role="tabpanel">
          {tab === "about" && (
            <div className="prefs-about">
              <section className="prefs-hero">
                <BrandAppIcon className="prefs-app-icon" />
                <p className="prefs-hero-tagline">你的本地贝斯扒谱工作站</p>
                <div className="prefs-hero-version-row">
                  <div className="prefs-hero-version">
                    <strong>{formatVersion(displayVersion)}</strong>
                    <span>
                      发布日期 {currentRelease?.date ? currentRelease.date : "—"}
                    </span>
                  </div>
                  {health?.os === "Darwin" && (
                    <button
                      type="button"
                      className={`prefs-icon-refresh ${iconRefreshing ? "is-busy" : ""} ${
                        iconRefreshed ? "is-done" : ""
                      }`}
                      onClick={() => void handleRefreshIcon()}
                      disabled={iconRefreshing}
                      aria-label={iconRefreshing ? "正在刷新图标缓存" : "刷新图标缓存"}
                      title={iconRefreshing ? "正在刷新图标缓存…" : "刷新图标缓存"}
                    >
                      {iconRefreshed ? (
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="m5 12.5 4.5 4.5L19 7.5" />
                        </svg>
                      ) : (
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v6h-6" />
                        </svg>
                      )}
                      <span>
                        {iconRefreshing ? "刷新中…" : iconRefreshed ? "已刷新" : "刷新图标"}
                      </span>
                    </button>
                  )}
                </div>
                <span className="sr-only" role="status" aria-live="polite">
                  {iconRefreshing ? "正在刷新图标缓存" : iconRefreshed ? "图标缓存已刷新" : ""}
                </span>
                <div className="prefs-hero-meta">
                  {health?.device && <span>{health.device.toUpperCase()}</span>}
                  <span>
                    {health
                      ? health.setupReady
                        ? "组件已就绪"
                        : "组件未就绪"
                      : "读取中…"}
                  </span>
                </div>
              </section>

              <section className="prefs-support">
                <h3 className="prefs-group-label">支持 XBass</h3>
                <p className="prefs-support-note">
                  如果 XBass 帮你省了扒谱时间，欢迎前往 Star 支持一下。
                </p>
                <div className="prefs-support-links">
                  {REPO_LINKS.map((repo) => (
                    <a
                      key={repo.href}
                      className="prefs-support-row"
                      href={repo.href}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <span className="prefs-support-icon">{repo.icon}</span>
                      <span className="prefs-support-copy">
                        <strong>{repo.name}</strong>
                        <span>{repo.detail}</span>
                      </span>
                      <span className="prefs-support-action">
                        前往 Star
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="M5 12h14M13 6l6 6-6 6" />
                        </svg>
                      </span>
                    </a>
                  ))}
                </div>
              </section>

              {iconError && (
                <p className="prefs-warning">刷新图标失败：{iconError}</p>
              )}
              {healthError && (
                <p className="prefs-warning">未能读取后端信息，请确认 XBass 后端已启动。</p>
              )}
              <p className="prefs-footnote">全部在本机完成，音频不会上传。</p>
            </div>
          )}

          {tab === "changelog" && (
            <div className="prefs-changelog">
              <div className="prefs-version-tabs" role="tablist" aria-label="版本">
                {CHANGELOG.map((release) => {
                  const active = release.version === selectedRelease?.version;
                  const isCurrent = release.version === currentVersion;
                  return (
                    <button
                      key={release.version}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      className={`prefs-version-tab ${active ? "active" : ""}`}
                      onClick={() => setSelectedVersion(release.version)}
                    >
                      {formatVersion(release.version)}
                      {isCurrent && (
                        <i
                          className="prefs-version-dot"
                          title="当前版本"
                          aria-label="当前版本"
                        />
                      )}
                    </button>
                  );
                })}
              </div>

              {selectedRelease && (
                <article className="prefs-release">
                  <header className="prefs-release-head">
                    <strong>{formatVersion(selectedRelease.version)}</strong>
                    <span>
                      发布日期 {selectedRelease.date ? selectedRelease.date : "—"}
                    </span>
                  </header>
                  {selectedRelease.groups.map((group) => (
                    <section className="prefs-release-group" key={group.title}>
                      <h4 className="prefs-group-title">
                        <span className={`prefs-group-tag ${group.kind}`}>
                          {group.title}
                        </span>
                      </h4>
                      <ul className="prefs-release-items">
                        {group.items.map((item, index) => (
                          <li key={index}>{renderInline(item)}</li>
                        ))}
                      </ul>
                    </section>
                  ))}
                </article>
              )}
            </div>
          )}

          {tab === "prefs" && (
            <div className="prefs-settings">
              <h3 className="prefs-group-label">当前项目</h3>
              <div className="prefs-group prefs-group-stem">
                <div className="prefs-row">
                  <div className="prefs-row-label">
                    <strong>分轨试听</strong>
                    <span>
                      {stemPreview.stems.length > 0
                        ? "控制试听栏开关和参与试听的轨道（仅当前项目）"
                        : "生成分轨后，可在这里控制试听栏和轨道显示"}
                    </span>
                  </div>
                  <div className="prefs-row-control">
                    <div className="stem-menu prefs-stem-menu" ref={stemMenuRef}>
                      <button
                        type="button"
                        className={`stem-select ${stemMenuOpen ? "is-open" : ""}`}
                        disabled={stemPreview.stems.length === 0}
                        onClick={() => setStemMenuOpen((open) => !open)}
                        aria-haspopup="dialog"
                        aria-expanded={stemMenuOpen}
                        title="分轨显示与试听栏"
                      >
                        <span>{stemPreview.summary}</span>
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="m6 9 6 6 6-6" />
                        </svg>
                      </button>
                      {stemMenuOpen && stemPreview.stems.length > 0 && (
                        <div
                          className="stem-popover prefs-stem-popover"
                          role="dialog"
                          aria-label="分轨与试听"
                        >
                          <div className="stem-popover-head">
                            <span>试听栏</span>
                            <button
                              type="button"
                              role="switch"
                              aria-checked={stemPreview.mixerVisible}
                              aria-label={
                                stemPreview.mixerVisible ? "隐藏分轨试听栏" : "显示分轨试听栏"
                              }
                              className={`stem-bar-switch ${stemPreview.mixerVisible ? "is-on" : ""}`}
                              title={
                                stemPreview.mixerVisible
                                  ? "隐藏整条分轨试听栏"
                                  : "显示整条分轨试听栏"
                              }
                              onClick={() =>
                                stemPreview.onToggleMixer(!stemPreview.mixerVisible)
                              }
                            >
                              <i aria-hidden="true" />
                            </button>
                          </div>
                          <div className="stem-popover-sep" aria-hidden="true" />
                          {stemPreview.stems.map((stem) => {
                            const visible = !stemPreview.hidden.includes(stem.name);
                            return (
                              <button
                                key={stem.name}
                                type="button"
                                aria-pressed={visible}
                                className={`stem-popover-item ${visible ? "" : "is-off"}`}
                                onClick={() => stemPreview.onToggleStem(stem.name)}
                              >
                                <span
                                  className={`stem-check ${visible ? "is-on" : ""}`}
                                  aria-hidden="true"
                                >
                                  {visible ? "✓" : ""}
                                </span>
                                <span
                                  className="stem-dot"
                                  style={{
                                    background:
                                      STEM_COLORS[stem.name] ?? "var(--blue)",
                                  }}
                                  aria-hidden="true"
                                />
                                <span>{stem.label}</span>
                              </button>
                            );
                          })}
                          <div className="stem-popover-sep" aria-hidden="true" />
                          {stemPreview.originalKeyNote && (
                            <p className="stem-popover-note">
                              {stemPreview.originalKeyNote}
                            </p>
                          )}
                          <div className="stem-popover-foot">
                            <button type="button" onClick={stemPreview.onShowAll}>
                              全部显示
                            </button>
                            <button type="button" onClick={stemPreview.onHideAll}>
                              全部隐藏
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
              <p className="prefs-hint prefs-stem-hint">音色在顶部播放栏调整。</p>

              <h3 className="prefs-group-label">通用</h3>
              <div className="prefs-group">
                <div className="prefs-row">
                  <div className="prefs-row-label">
                    <strong>谱面显示</strong>
                    <span>选择同时显示五线谱与四线谱，或只显示四线谱</span>
                  </div>
                  <div className="prefs-row-control">
                    <div
                      className="prefs-segmented"
                      role="group"
                      aria-label="谱面显示"
                    >
                      <button
                        type="button"
                        className={staveMode === "scoreTab" ? "active" : ""}
                        aria-pressed={staveMode === "scoreTab"}
                        onClick={() => onChangeStaveMode("scoreTab")}
                      >
                        谱+四线
                      </button>
                      <button
                        type="button"
                        className={staveMode === "tab" ? "active" : ""}
                        aria-pressed={staveMode === "tab"}
                        onClick={() => onChangeStaveMode("tab")}
                      >
                        仅四线谱
                      </button>
                    </div>
                  </div>
                </div>
                <div className="prefs-row">
                  <div className="prefs-row-label">
                    <strong>启动时恢复上次项目</strong>
                    <span>关闭后每次启动都从空白开始，不自动打开上次的项目</span>
                  </div>
                  <div className="prefs-row-control">
                    <PrefSwitch
                      checked={prefs.restoreLastProject}
                      label="启动时恢复上次项目"
                      onChange={(value) =>
                        onChangePrefs({ restoreLastProject: value })
                      }
                    />
                  </div>
                </div>
                <div className="prefs-row">
                  <div className="prefs-row-label">
                    <strong>任务完成提示音</strong>
                    <span>任务完成时播放一段本地提示音</span>
                  </div>
                  <div className="prefs-row-control">
                    <PrefSwitch
                      checked={prefs.completionSound}
                      label="任务完成提示音"
                      onChange={(value) => onChangePrefs({ completionSound: value })}
                    />
                  </div>
                </div>
              </div>

              <h3 className="prefs-group-label">快捷键</h3>
              <div className="prefs-group">
                {SHORTCUT_DEFS.map((def) => {
                  const isRecording = recording === def.id;
                  const isDefault = shortcuts[def.id] === def.defaultKey;
                  return (
                    <div
                      className={`prefs-row prefs-shortcut-row ${
                        isRecording ? "is-recording" : ""
                      }`}
                      key={def.id}
                    >
                      <div className="prefs-row-label">
                        <strong>{def.label}</strong>
                        <span>{def.description}</span>
                        {isRecording && shortcutError && (
                          <span className="prefs-shortcut-error" role="alert">
                            {shortcutError}
                          </span>
                        )}
                      </div>
                      <div className="prefs-row-control prefs-shortcut-control">
                        {!isDefault && !isRecording && (
                          <button
                            type="button"
                            className="prefs-shortcut-reset"
                            onClick={() => {
                              onResetShortcut(def.id);
                              setShortcutError(null);
                            }}
                          >
                            恢复默认
                          </button>
                        )}
                        <button
                          type="button"
                          className={`prefs-shortcut-key ${
                            isRecording ? "is-recording" : ""
                          }`}
                          aria-label={`修改${def.label}快捷键`}
                          title="点击后按下新的快捷键，按 Esc 取消"
                          aria-live="polite"
                          onClick={() => {
                            setRecording(def.id);
                            setShortcutError(null);
                          }}
                        >
                          {isRecording ? "按下快捷键…" : formatShortcut(shortcuts[def.id])}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
              <p className="prefs-hint">
                点击按键开始录制，按 Esc 取消；在输入框和弹窗中不会触发快捷键。
              </p>

              <h3 className="prefs-group-label">数据目录</h3>
              <div className="prefs-group">
                <div className="prefs-row prefs-dir-row">
                  <div className="prefs-row-label">
                    <strong>数据目录</strong>
                    <span className="prefs-path" title={dataDir}>
                      {dataDir}
                    </span>
                  </div>
                  <div className="prefs-row-control">
                    <button
                      type="button"
                      className="prefs-dir-open"
                      onClick={() => void handleOpenDir("data")}
                      disabled={openDirBusy === "data"}
                    >
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
                      </svg>
                      {openDirBusy === "data" ? "正在打开…" : "打开"}
                    </button>
                  </div>
                </div>
                <div className="prefs-row prefs-dir-row">
                  <div className="prefs-row-label">
                    <strong>日志目录</strong>
                    <span className="prefs-path" title={logsDir}>
                      {logsDir}
                    </span>
                  </div>
                  <div className="prefs-row-control">
                    <button
                      type="button"
                      className="prefs-dir-open"
                      onClick={() => void handleOpenDir("logs")}
                      disabled={openDirBusy === "logs"}
                    >
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
                      </svg>
                      {openDirBusy === "logs" ? "正在打开…" : "打开"}
                    </button>
                  </div>
                </div>
              </div>

              {dirError && (
                <p className="prefs-warning prefs-dir-error">
                  无法打开{dirError.kind === "data" ? "数据目录" : "日志目录"}：
                  {dirError.message}
                </p>
              )}
              {healthError && (
                <p className="prefs-warning prefs-dir-error">
                  未能读取后端信息，请确认 XBass 后端已启动。
                </p>
              )}

              <div className="prefs-actions">
                <span>{resetDone ? "已恢复默认设置" : "修改会立即生效并保存在本机"}</span>
                <button type="button" onClick={handleReset}>
                  恢复默认设置
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
