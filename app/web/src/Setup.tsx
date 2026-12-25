import { useCallback, useEffect, useRef, useState } from "react";
import App from "./App";
import { BrandMark } from "./branding";

type ProfileInfo = {
  id: string;
  label: string;
  downloadBytes: number;
  requiredBytes: number;
  recommended: boolean;
  /** False when the machine cannot use this profile (e.g. no NVIDIA GPU). */
  available?: boolean;
  reason?: string;
};

type GpuInfo = {
  detected: boolean;
  names: string[];
  nvidiaSmi?: string | null;
};

type ComponentStatus = {
  key: string;
  label: string;
  ready: boolean;
  bytes: number;
};

type InstallState = {
  running: boolean;
  phase: string;
  progress: number;
  detail?: string;
  error?: string | null;
  profile?: string | null;
  bytes?: number;
  totalBytes?: number;
  speed?: number;
  startedAt?: number;
};

type SetupStatus = {
  packaged: boolean;
  ready: boolean;
  platform?: string;
  profile: string;
  profiles: ProfileInfo[];
  gpu?: GpuInfo;
  components: ComponentStatus[];
  progress: number;
  phase: string;
  detail: string;
  freeBytes?: number;
  requiredBytes?: number;
  downloadBytes?: number;
  install?: InstallState;
};

const PHASES: Record<string, string> = {
  check: "检查系统与磁盘空间",
  python: "准备 Python 运行环境",
  models: "下载分轨、转录、测速模型",
  tools: "安装 ffmpeg 与 Node",
  verify: "校验安装结果",
  ready: "准备完成",
  error: "安装失败",
};

const STEPS = ["check", "python", "models", "tools", "verify"] as const;

function mb(bytes: number | undefined): string {
  if (!bytes || bytes < 0) return "—";
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  return `${Math.round(bytes / 1024 ** 2)} MB`;
}

function rate(bytesPerSecond: number | undefined): string {
  if (!bytesPerSecond || bytesPerSecond < 0) return "";
  if (bytesPerSecond >= 1024 ** 2) {
    return `${(bytesPerSecond / 1024 ** 2).toFixed(1)} MB/s`;
  }
  return `${Math.round(bytesPerSecond / 1024)} KB/s`;
}

function stepIndex(phase: string | undefined): number {
  const index = STEPS.indexOf((phase || "check") as (typeof STEPS)[number]);
  return index < 0 ? 0 : index;
}

function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return minutes > 0 ? `${minutes}:${String(rest).padStart(2, "0")}` : `${rest}s`;
}

export default function SetupGate() {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [profile, setProfile] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [log, setLog] = useState<string | null>(null);
  const pollRef = useRef<number | null>(null);
  const [tick, setTick] = useState(() => Date.now());
  const lastPhaseRef = useRef("check");

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/setup/status", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as SetupStatus;
      const nextPhase = data.install?.phase || data.phase;
      if (nextPhase && nextPhase !== "error" && nextPhase !== "ready") {
        lastPhaseRef.current = nextPhase;
      }
      setStatus(data);
      setError(null);
      setProfile((prev) => {
        const keep = prev
          ? data.profiles.find((item) => item.id === prev && item.available !== false)
          : undefined;
        if (keep) return prev;
        const fallback = data.profiles.find(
          (item) => item.id === data.profile && item.available !== false,
        );
        return fallback?.id ?? data.profile ?? null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const installRunning = status?.install?.running ?? false;
  const ready = Boolean(status && !status.packaged) || Boolean(status?.ready);

  useEffect(() => {
    if (!installRunning) return;
    const id = window.setInterval(() => setTick(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [installRunning]);

  useEffect(() => {
    if (ready) return;
    const delay = installRunning ? 900 : 4000;
    pollRef.current = window.setTimeout(() => {
      void load();
    }, delay);
    return () => {
      if (pollRef.current) window.clearTimeout(pollRef.current);
    };
  }, [ready, installRunning, status, load]);

  const start = async () => {
    setStarting(true);
    setLog(null);
    setError(null);
    try {
      const chosen = profile || status?.profile || "";
      const info = status?.profiles.find((item) => item.id === chosen);
      if (info && info.available === false) {
        setError(
          info.reason ? `${info.label} 不可用：${info.reason}` : `${info.label} 当前不可用`,
        );
        return;
      }
      const query = chosen ? `?profile=${encodeURIComponent(chosen)}` : "";
      const res = await fetch(`/api/setup/start${query}`, { method: "POST" });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setStarting(false);
    }
  };

  const cancel = async () => {
    try {
      await fetch("/api/setup/cancel", { method: "POST" });
    } catch {
      /* the next status poll surfaces the real error */
    }
  };

  const showLog = async () => {
    try {
      const res = await fetch("/api/setup/log", { cache: "no-store" });
      setLog(await res.text());
    } catch (err) {
      setLog(err instanceof Error ? err.message : String(err));
    }
  };

  if (ready) {
    return <App />;
  }

  if (!status) {
    return (
      <div className="setup-shell">
        <div className="setup-card setup-loading">
          <div className="setup-spinner" aria-hidden="true" />
          <p>{error ? `无法连接 XBass 后端：${error}` : "正在检查运行组件…"}</p>
          {error ? (
            <button onClick={() => void load()}>重试</button>
          ) : null}
        </div>
      </div>
    );
  }

  const install = status.install;
  const activeProfile =
    status.profiles.find(
      (item) =>
        item.id === (install?.profile || profile || status.profile) &&
        item.available !== false,
    ) ||
    status.profiles.find((item) => item.available !== false) ||
    status.profiles[0];
  const rawPhase = install?.phase || status.phase;
  const phase = rawPhase === "error" ? lastPhaseRef.current : rawPhase;
  const current = rawPhase === "error" ? stepIndex(phase) : stepIndex(rawPhase);
  const progress = install?.running ? install.progress : status.progress;
  const detail = install?.detail || status.detail;
  const failure = install?.error;
  const notEnough =
    Boolean(status.freeBytes && activeProfile) &&
    (status.freeBytes || 0) < (activeProfile?.requiredBytes || 0);
  const noProfile = !activeProfile || activeProfile.available === false;
  const elapsed =
    installRunning && install?.startedAt
      ? Math.max(0, tick / 1000 - install.startedAt)
      : 0;
  // Live throughput and ETA: the backend samples the download every 0.5 s and
  // sends a rolling average, so this number moves instead of jumping.
  const speed = installRunning ? install?.speed || 0 : 0;
  const remaining =
    install?.totalBytes && install.bytes ? install.totalBytes - install.bytes : 0;
  const eta = speed > 0 && remaining > 0 ? remaining / speed : 0;

  return (
    <div className="setup-shell">
      <div className="setup-card">
        <header className="setup-head">
          <div className="setup-brand">
            <BrandMark className="setup-logo" />
            <div>
              <h1>欢迎使用 XBass</h1>
              <p>首次启动需要准备本地运行组件，音频始终留在本机。</p>
            </div>
          </div>
        </header>

        {!install?.running && !failure ? (
          <>
            <div className="setup-profiles">
              {status.profiles.map((item) => {
                const unavailable = item.available === false;
                return (
                  <button
                    key={item.id}
                    type="button"
                    disabled={unavailable}
                    title={unavailable ? item.reason || "当前不可用" : undefined}
                    className={`setup-profile${item.id === activeProfile?.id ? " active" : ""}`}
                    onClick={() => {
                      if (!unavailable) setProfile(item.id);
                    }}
                  >
                    <span className="setup-profile-title">
                      {item.label}
                      {item.recommended ? <em>推荐</em> : null}
                    </span>
                    <span className="setup-profile-meta">
                      {unavailable
                        ? item.reason || "当前不可用"
                        : `下载约 ${mb(item.downloadBytes)} · 需要 ${mb(item.requiredBytes)} 磁盘`}
                    </span>
                  </button>
                );
              })}
            </div>

            {status.platform === "win-x64" && status.gpu ? (
              <p className="setup-note">
                {status.gpu.detected
                  ? `检测到 NVIDIA 显卡：${status.gpu.names.join("、")}`
                  : "未检测到可用的 NVIDIA 显卡，将使用 CPU 兼容模式（较慢，效果不变）。"}
              </p>
            ) : null}

            <ul className="setup-list">
              {status.components.map((item) => (
                <li key={item.key} className={item.ready ? "ready" : ""}>
                  <span className={`setup-dot${item.ready ? " ready" : ""}`} />
                  <span>{item.label}</span>
                  <span className="setup-size">{mb(item.bytes)}</span>
                </li>
              ))}
            </ul>

            <p className="setup-note">
              安装过程只下载模型和运行库，不会上传音频。完成后可离线使用。
              {typeof status.freeBytes === "number" && status.freeBytes > 0
                ? ` 当前可用磁盘 ${mb(status.freeBytes)}。`
                : ""}
            </p>
            {notEnough ? (
              <p className="setup-error">
                磁盘空间不足：需要约 {mb(activeProfile?.requiredBytes)}，请清理后再试。
              </p>
            ) : null}
            {error ? <p className="setup-error">{error}</p> : null}

            <div className="setup-actions">
              <button
                className="primary setup-start"
                onClick={() => void start()}
                disabled={starting || notEnough || noProfile}
              >
                {starting ? "正在启动…" : "开始安装"}
              </button>
              <span className="setup-hint">约 5–15 分钟，取决于网速</span>
            </div>
          </>
        ) : null}

        {install?.running || failure ? (
          <>
            <ol className="setup-steps">
              {STEPS.map((key, index) => {
                const state =
                  failure && index === current
                    ? "failed"
                    : index < current || phase === "ready"
                      ? "done"
                      : index === current
                        ? "active"
                        : "";
                return (
                  <li key={key} className={state}>
                    <span className="setup-step-dot">{index + 1}</span>
                    <span>{PHASES[key]}</span>
                  </li>
                );
              })}
            </ol>

            <div
              className="setup-progress"
              role="progressbar"
              aria-label="组件安装进度"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progress}
            >
              <i style={{ width: `${Math.max(0, Math.min(100, progress))}%` }} />
            </div>
            <div className="setup-progress-meta">
              <span>{PHASES[phase] || phase}</span>
              <span>
                {install?.totalBytes && (install.bytes ?? 0) <= install.totalBytes
                  ? `${mb(install.bytes)} / ${mb(install.totalBytes)}`
                  : install?.bytes
                    ? mb(install.bytes)
                    : `${Math.round(progress)}%`}
                {speed ? ` · ${rate(speed)}` : ""}
                {eta > 0 ? ` · 剩余约 ${clock(eta)}` : ""}
                {elapsed > 0 ? ` · 已用 ${clock(elapsed)}` : ""}
              </span>
            </div>
            {!failure && <p className="setup-detail">{detail}</p>}

            {failure ? (
              <div className="setup-failure">
                <p className="setup-error">{error || failure}</p>
                <div className="setup-actions">
                  <button className="primary" onClick={() => void start()}>
                    重试
                  </button>
                  <button onClick={() => void showLog()}>查看日志</button>
                </div>
              </div>
            ) : (
              <div className="setup-actions">
                <button onClick={() => void cancel()}>取消安装</button>
                <span className="setup-hint">中途关闭后，下次启动会从已完成的阶段继续</span>
              </div>
            )}

            {log !== null ? <pre className="setup-log">{log || "（暂无日志）"}</pre> : null}
          </>
        ) : null}
      </div>
    </div>
  );
}
