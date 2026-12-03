import { useCallback, useEffect, useRef, useState } from "react";
import * as alphaTab from "@coderline/alphatab";

type Job = {
  status: "queued" | "running" | "done" | "error";
  message?: string;
  error?: string;
  elapsed?: number;
  result?: {
    title: string;
    gp: string;
    alphatex: string;
    midi: string;
  };
};

type HistoryItem = { note: any; fret: number; string: number };

export default function App() {
  const hostRef = useRef<HTMLDivElement>(null);
  const apiRef = useRef<any>(null);
  const pollRef = useRef<number | null>(null);
  const selectedRef = useRef<any>(null);
  const originalColorRef = useRef<any>(undefined);
  const historyRef = useRef<HistoryItem[]>([]);

  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [score, setScore] = useState<any>(null);
  const [selected, setSelected] = useState<any>(null);
  const [fret, setFret] = useState(0);
  const [string, setString] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [busy, setBusy] = useState(false);
  const [historyLen, setHistoryLen] = useState(0);

  const selectNote = useCallback((note: any) => {
    const api = apiRef.current;
    if (selectedRef.current && selectedRef.current !== note) {
      selectedRef.current.style.color = originalColorRef.current;
    }
    selectedRef.current = note;
    originalColorRef.current = note.style?.color;
    if (note.style) {
      note.style.color = new alphaTab.model.Color(220, 38, 38);
    }
    setSelected(note);
    setFret(note.fret);
    setString(note.string);
    api?.render();
  }, []);

  useEffect(() => {
    if (!hostRef.current) return;

    const api = new alphaTab.AlphaTabApi(hostRef.current, {
      core: {
        fontDirectory: `${import.meta.env.BASE_URL}font/`,
      },
      player: {
        enablePlayer: true,
        soundFont: `${import.meta.env.BASE_URL}soundfont/sonivox.sf2`,
      },
      display: {
        layoutMode: alphaTab.LayoutMode.Page,
        scale: 1.0,
      },
    } as any);

    apiRef.current = api;
    if (import.meta.env.DEV) {
      (window as any).__xbassApi = api;
    }
    api.scoreLoaded.on((s: any) => setScore(s));
    api.playerStateChanged.on((args: any) =>
      setPlaying(args.state === alphaTab.synth.PlayerState.Playing),
    );
    api.noteMouseDown.on((note: any) => selectNote(note));
    api.error.on((e: any) => setError(String(e)));

    return () => {
      api.destroy();
      apiRef.current = null;
      if (import.meta.env.DEV && (window as any).__xbassApi === api) {
        delete (window as any).__xbassApi;
      }
    };
  }, [selectNote]);

  useEffect(() => {
    if (import.meta.env.DEV) {
      (window as any).__xbassSelectNote = selectNote;
    }
    return () => {
      if (import.meta.env.DEV) {
        delete (window as any).__xbassSelectNote;
      }
    };
  }, [selectNote]);

  useEffect(() => {
    if (apiRef.current) {
      apiRef.current.playbackSpeed = speed;
    }
  }, [speed]);

  useEffect(() => {
    return () => {
      if (pollRef.current !== null) {
        window.clearInterval(pollRef.current);
      }
    };
  }, []);

  const loadProject = useCallback(async (id: string) => {
    const res = await fetch(`/api/projects/${id}/gp`);
    if (!res.ok) {
      setError(`加载 GP 失败：${res.status}`);
      return;
    }
    const bytes = new Uint8Array(await res.arrayBuffer());
    apiRef.current?.load(bytes);
  }, []);

  const upload = useCallback(
    async (file: File) => {
      setError(null);
      setJob(null);
      setScore(null);
      setSelected(null);
      selectedRef.current = null;
      historyRef.current = [];
      setHistoryLen(0);
      setBusy(true);
      if (pollRef.current !== null) window.clearInterval(pollRef.current);

      const fd = new FormData();
      fd.append("file", file);

      try {
        const res = await fetch("/api/transcribe", { method: "POST", body: fd });
        if (!res.ok) {
          setError(await res.text());
          setBusy(false);
          return;
        }
        const data = await res.json();
        const id: string = data.jobId;
        setJobId(id);

        pollRef.current = window.setInterval(async () => {
          const r = await fetch(`/api/jobs/${id}`);
          const j: Job = await r.json();
          setJob(j);
          if (j.status === "done") {
            if (pollRef.current !== null) window.clearInterval(pollRef.current);
            pollRef.current = null;
            setBusy(false);
            await loadProject(id);
          } else if (j.status === "error") {
            if (pollRef.current !== null) window.clearInterval(pollRef.current);
            pollRef.current = null;
            setBusy(false);
            setError(j.error ?? "转录失败");
          }
        }, 1000);
      } catch (e) {
        setError(String(e));
        setBusy(false);
      }
    },
    [loadProject],
  );

  const onFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) void upload(file);
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const file = e.dataTransfer.files?.[0];
    if (file) void upload(file);
  };

  const applyEdit = () => {
    const note = selectedRef.current;
    const api = apiRef.current;
    if (!note || !api) return;
    const maxString = note.beat?.voice?.bar?.staff?.tuning?.length ?? 4;
    const nextString = Math.max(1, Math.min(maxString, string));
    historyRef.current.push({ note, fret: note.fret, string: note.string });
    setHistoryLen(historyRef.current.length);
    note.fret = Math.max(0, Math.min(24, fret));
    note.string = nextString;
    setString(nextString);
    setFret(note.fret);
    api.render();
  };

  const undo = () => {
    const item = historyRef.current.pop();
    const api = apiRef.current;
    if (!item || !api) return;
    setHistoryLen(historyRef.current.length);
    item.note.fret = item.fret;
    item.note.string = item.string;
    setSelected(item.note);
    setFret(item.fret);
    setString(item.string);
    api.render();
  };

  const downloadGp = async () => {
    const api = apiRef.current;
    if (!api?.score) return;
    const bytes: Uint8Array = new alphaTab.exporter.Gp7Exporter().export(
      api.score,
      api.settings,
    );
    if (jobId) {
      try {
        await fetch(`/api/projects/${jobId}/gp`, {
          method: "PUT",
          body: bytes as unknown as BodyInit,
        });
      } catch {
        // Download still works even if saving the edited copy fails.
      }
    }
    const blob = new Blob([bytes.buffer as ArrayBuffer], {
      type: "application/octet-stream",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `xbass-${jobId ?? "score"}.gp`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const maxString = selected?.beat?.voice?.bar?.staff?.tuning?.length ?? 4;
  const barNumber = selected ? selected.beat.voice.bar.index + 1 : null;
  const trackName = selected?.beat?.voice?.bar?.staff?.track?.name;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">XB</span>
          <div>
            <h1>XBass</h1>
            <p>音频 → 贝斯谱 → Guitar Pro</p>
          </div>
        </div>
        <div className="top-actions">
          <label className={`upload ${busy ? "disabled" : ""}`}>
            <input type="file" accept="audio/*" onChange={onFile} disabled={busy} />
            {busy ? "处理中…" : "选择音频"}
          </label>
          <button onClick={() => apiRef.current?.playPause()} disabled={!score}>
            {playing ? "暂停" : "播放"}
          </button>
          <button onClick={() => apiRef.current?.stop()} disabled={!score}>
            停止
          </button>
          <button onClick={downloadGp} disabled={!score}>
            导出 GP7
          </button>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <section>
            <h2>项目</h2>
            <div
              className="dropzone"
              onDragOver={(e) => e.preventDefault()}
              onDrop={onDrop}
            >
              <p>拖入 mp3 / wav</p>
              <p className="hint">本地处理，不上传云端</p>
            </div>
            {job && (
              <div className={`status ${job.status}`}>
                <strong>{job.status}</strong>
                <span>{job.message}</span>
                {job.elapsed != null && <span>{job.elapsed}s</span>}
                {job.error && <pre className="error">{job.error}</pre>}
              </div>
            )}
            {error && <pre className="error">{error}</pre>}
          </section>

          <section>
            <h2>乐谱</h2>
            {score ? (
              <dl className="meta">
                <dt>标题</dt>
                <dd>{score.title || "未命名"}</dd>
                <dt>速度</dt>
                <dd>{Math.round(score.tempo)} BPM</dd>
                <dt>小节</dt>
                <dd>{score.masterBars.length}</dd>
                <dt>轨道</dt>
                <dd>{score.tracks.map((t: any) => t.name).join(" / ")}</dd>
              </dl>
            ) : (
              <p className="muted">还没有乐谱</p>
            )}
          </section>

          <section>
            <h2>选中音符</h2>
            {selected ? (
              <div className="inspector">
                <div className="selected-line">
                  第 {barNumber} 小节 · {trackName}
                </div>
                <label>
                  弦
                  <input
                    type="number"
                    min={1}
                    max={maxString}
                    value={string}
                    onChange={(e) => setString(Number(e.target.value))}
                  />
                </label>
                <label>
                  品
                  <input
                    type="number"
                    min={0}
                    max={24}
                    value={fret}
                    onChange={(e) => setFret(Number(e.target.value))}
                  />
                </label>
                <div className="row">
                  <button onClick={applyEdit}>应用</button>
                  <button onClick={undo} disabled={historyLen === 0}>
                    撤销
                  </button>
                </div>
                <p className="hint">点击谱面中的音符即可选中；改完点“应用”。</p>
              </div>
            ) : (
              <p className="muted">点击谱面中的音符</p>
            )}
          </section>

          <section>
            <h2>播放</h2>
            <label className="speed">
              速度 {speed.toFixed(1)}x
              <input
                type="range"
                min={0.5}
                max={1.5}
                step={0.1}
                value={speed}
                onChange={(e) => setSpeed(Number(e.target.value))}
              />
            </label>
          </section>
        </aside>

        <main className="viewer">
          <div ref={hostRef} className="alphaTab" />
          {!score && !busy && (
            <div className="empty">
              <h2>导入一首歌，先出贝斯草稿</h2>
              <p>支持 mp3 / wav / flac；处理在本机完成。</p>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}