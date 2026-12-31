import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";

export type StemTrack = {
  name: string;
  label: string;
  ext: string;
  bytes: number;
  lossless?: boolean;
};

type TrackPref = { volume: number; muted: boolean };
type MixState = { selected: string; tracks: Record<string, TrackPref> };

type StemMixerProps = {
  jobId: string;
  stems: StemTrack[];
  /** Track names hidden from the channel strip (their audio is silenced too). */
  hidden?: string[];
  /** Called whenever this mixer starts playback, so the score player can stop. */
  onPlay: () => void;
  /** Called when the user seeks the preview, so the score can follow along. */
  onSeek?: (seconds: number) => void;
  /** Reported while the preview plays so the score can follow the progress. */
  onTime?: (seconds: number) => void;
  /** Report failures such as being unable to reveal the project folder. */
  onError?: (message: string) => void;
};

export type StemMixerHandle = {
  pause: () => void;
  togglePlay: () => void;
};

const MIX_KEY_PREFIX = "xbass:mix:";
const WAVE_BUCKETS = 1400;
const WAVE_COLOR = "#3b82f6";
const WAVE_IDLE = "rgba(148, 163, 184, 0.34)";
// Chrome gives muted media elements an earlier clock than audible ones, which
// used to force a periodic seek loop (and audible clicks). Keeping muted tracks
// on the output path at -80 dB avoids that without making them audible.
const MUTE_VOLUME = 0.0001;

// Release an <audio> element and abort any in-flight media request. Removing
// it from the DOM (or only pausing it) can leave Chrome holding HTTP/1.1
// connections to the dev/API origin; with several large stems that starves
// normal fetches such as /gp and /stems.
function releaseAudioElement(element: HTMLAudioElement) {
  try {
    element.pause();
    element.removeAttribute("src");
    element.load();
  } catch {
    // The element may already be torn down.
  }
}

function mixKey(jobId: string): string {
  return `${MIX_KEY_PREFIX}${jobId}`;
}

function defaultMix(stems: StemTrack[]): MixState {
  const tracks: Record<string, TrackPref> = {};
  for (const stem of stems) {
    tracks[stem.name] = { volume: 100, muted: false };
  }
  const selected =
    stems.find((stem) => stem.name === "bass")?.name ?? stems[0]?.name ?? "";
  return { selected, tracks };
}

function loadMix(jobId: string, stems: StemTrack[]): MixState {
  const base = defaultMix(stems);
  try {
    const raw = localStorage.getItem(mixKey(jobId));
    if (!raw) return base;
    const data = JSON.parse(raw) as Partial<MixState>;
    const names = new Set(stems.map((stem) => stem.name));
    const tracks = { ...base.tracks };
    if (data.tracks && typeof data.tracks === "object") {
      for (const stem of stems) {
        const saved = data.tracks[stem.name];
        if (!saved) continue;
        tracks[stem.name] = {
          volume:
            typeof saved.volume === "number"
              ? Math.min(100, Math.max(0, Math.round(saved.volume)))
              : tracks[stem.name].volume,
          muted:
            typeof saved.muted === "boolean"
              ? saved.muted
              : tracks[stem.name].muted,
        };
      }
    }
    const selected =
      typeof data.selected === "string" && names.has(data.selected)
        ? data.selected
        : base.selected;
    return { selected, tracks };
  } catch {
    return base;
  }
}

function formatTime(value: number): string {
  if (!Number.isFinite(value) || value < 0) return "0:00";
  const total = Math.floor(value);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

// Peak extraction only needs to decode samples, not play audio. Prefer an
// OfflineAudioContext so autoplay policy / active-context limits can never
// leave the waveform stuck as a flat line.
async function decodeAudioForPeaks(bytes: ArrayBuffer): Promise<AudioBuffer> {
  const OfflineCtor: typeof OfflineAudioContext | undefined =
    window.OfflineAudioContext ??
    (window as any).webkitOfflineAudioContext;
  if (OfflineCtor) {
    try {
      const context = new OfflineCtor(1, 1, 44100);
      return await context.decodeAudioData(bytes.slice(0));
    } catch {
      // Fall through to a live context for browsers that reject this file in
      // an offline context.
    }
  }
  const Ctor = window.AudioContext ?? (window as any).webkitAudioContext;
  if (!Ctor) throw new Error("AudioContext unavailable");
  const context = new Ctor();
  try {
    return await context.decodeAudioData(bytes.slice(0));
  } finally {
    void context.close().catch(() => {});
  }
}

export const STEM_COLORS: Record<string, string> = {
  bass: "#3b82f6",
  drums: "#f59e0b",
  vocals: "#ec4899",
  other: "#22c55e",
};

function computePeaks(buffer: AudioBuffer, buckets: number): Float32Array {
  const peaks = new Float32Array(buckets);
  const channels = Array.from({ length: buffer.numberOfChannels }, (_, index) =>
    buffer.getChannelData(index),
  );
  const length = buffer.length;
  if (length === 0) return peaks;
  const step = length / buckets;
  // Sampling a subset per bucket keeps long WAVs fast without changing the
  // shape people see. Peaks only need to be visually faithful.
  const stride = Math.max(1, Math.floor(step / 80));
  for (let bucket = 0; bucket < buckets; bucket += 1) {
    const start = Math.floor(bucket * step);
    const end = Math.min(length, Math.floor((bucket + 1) * step));
    let peak = 0;
    for (let sample = start; sample < end; sample += stride) {
      for (const channel of channels) {
        const value = Math.abs(channel[sample]);
        if (value > peak) peak = value;
      }
    }
    peaks[bucket] = peak;
  }
  // Normalise each track to its own loudest peak so quiet stems (e.g. bass)
  // still read as a waveform instead of a near-flat line. Cap the boost so
  // silence does not turn into noise.
  let max = 0;
  for (let index = 0; index < buckets; index += 1) {
    if (peaks[index] > max) max = peaks[index];
  }
  if (max > 0.001) {
    const gain = Math.min(4, 1 / max);
    for (let index = 0; index < buckets; index += 1) {
      peaks[index] = Math.min(1, peaks[index] * gain);
    }
  }
  return peaks;
}

function drawWaveform(
  context: CanvasRenderingContext2D,
  peaks: Float32Array,
  width: number,
  height: number,
  color: string,
) {
  if (peaks.length === 0) return;
  const middle = height / 2;
  const amp = Math.max(1, height - 8);
  const columns = Math.max(1, Math.round(width));
  // Interpolate the peak buckets onto pixel columns and draw one continuous
  // silhouette. This avoids the chunky 1px-bar look on narrow waveforms.
  const values = new Float32Array(columns);
  for (let x = 0; x < columns; x += 1) {
    const pos =
      columns === 1 ? 0 : (x / (columns - 1)) * (peaks.length - 1);
    const index = Math.floor(pos);
    const next = Math.min(peaks.length - 1, index + 1);
    const mix = pos - index;
    const value = peaks[index] * (1 - mix) + peaks[next] * mix;
    values[x] = Math.pow(Math.max(0, Math.min(1, value)), 0.72) * amp;
  }

  context.beginPath();
  context.moveTo(0, middle - values[0] / 2);
  for (let x = 1; x < columns; x += 1) {
    context.lineTo(x, middle - values[x] / 2);
  }
  for (let x = columns - 1; x >= 0; x -= 1) {
    context.lineTo(x, middle + values[x] / 2);
  }
  context.closePath();
  context.fillStyle = color;
  context.fill();
}

function StemVolume({
  value,
  label,
  onChange,
}: {
  value: number;
  label: string;
  onChange: (value: number) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const valueRef = useRef(value);
  valueRef.current = value;

  const commit = useCallback(
    (next: number) => {
      onChange(Math.round(Math.min(100, Math.max(0, next))));
    },
    [onChange],
  );

  useEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      commit(valueRef.current + (event.deltaY < 0 ? 2 : -2));
    };
    input.addEventListener("wheel", onWheel, { passive: false });
    return () => input.removeEventListener("wheel", onWheel);
  }, [commit]);

  return (
    <div className="stem-volume">
      <input
        ref={inputRef}
        type="range"
        min={0}
        max={100}
        step={1}
        value={value}
        aria-label={`${label}音量`}
        title={`${label}音量 ${value}% · 拖动或滚轮调节`}
        style={{ "--fill": `${value}%` } as CSSProperties}
        onChange={(event) => commit(Number(event.target.value))}
        onDoubleClick={() => commit(100)}
      />
      <span className="stem-volume-value" aria-hidden="true">
        {value}
      </span>
    </div>
  );
}

function StemMute({
  muted,
  label,
  onToggle,
}: {
  muted: boolean;
  label: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className={`stem-mute ${muted ? "is-on" : ""}`}
      aria-pressed={muted}
      aria-label={muted ? `取消静音${label}` : `静音${label}`}
      onClick={onToggle}
    >
      <span className="stem-mute-dot" aria-hidden="true" />
      <span className="stem-mute-text">M</span>
      <span className="stem-tip" role="tooltip">
        {muted ? `${label}已静音 · 点击取消` : `静音${label}`}
      </span>
    </button>
  );
}

const StemMixer = forwardRef<StemMixerHandle, StemMixerProps>(function StemMixer(
  { jobId, stems, hidden, onPlay, onSeek, onTime, onError },
  ref,
) {
  const [mix, setMix] = useState<MixState>(() => loadMix(jobId, stems));
  const [playing, setPlaying] = useState(false);
  const [displayTime, setDisplayTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [peaks, setPeaks] = useState<Float32Array | null>(null);
  const [waveLoading, setWaveLoading] = useState(false);
  const [revealing, setRevealing] = useState(false);
  const [scrub, setScrub] = useState<{ fraction: number; time: number } | null>(
    null,
  );
  const [hover, setHover] = useState<{ fraction: number; time: number } | null>(
    null,
  );

  const audioRefs = useRef(new Map<string, HTMLAudioElement>());
  const releaseTimerRef = useRef<number | null>(null);
  const attachAudio = useCallback((element: HTMLAudioElement | null) => {
    if (!element) return;
    const name = element.dataset.stem;
    if (name) audioRefs.current.set(name, element);
  }, []);
  const peaksCache = useRef(new Map<string, Float32Array>());
  const peaksRef = useRef<Float32Array | null>(null);
  const waveRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const rafRef = useRef<number | null>(null);
  const timeRef = useRef(0);
  const durationRef = useRef(0);
  const scrubRef = useRef<number | null>(null);
  const hoverRef = useRef<number | null>(null);
  const playingRef = useRef(false);
  const wasPlayingRef = useRef(false);
  const lastUiRef = useRef(0);
  const onPlayRef = useRef(onPlay);
  onPlayRef.current = onPlay;
  const onSeekRef = useRef(onSeek);
  onSeekRef.current = onSeek;
  const onTimeRef = useRef(onTime);
  onTimeRef.current = onTime;

  const clockName = stems[0]?.name ?? "";
  const hiddenNames = useMemo(() => new Set(hidden ?? []), [hidden]);
  const visibleStems = useMemo(
    () => stems.filter((stem) => !hiddenNames.has(stem.name)),
    [stems, hiddenNames],
  );
  const selected = mix.selected;
  const selectedLabel =
    stems.find((stem) => stem.name === selected)?.label ?? "轨道";
  const selectedColor = STEM_COLORS[selected] ?? WAVE_COLOR;
  const colorRef = useRef(selectedColor);
  colorRef.current = selectedColor;

  playingRef.current = playing;
  durationRef.current = duration;
  scrubRef.current = scrub ? scrub.fraction : null;
  peaksRef.current = peaks;

  const drawWave = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const context = canvas.getContext("2d");
    if (!context) return;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(1, Math.round(rect.width));
    const height = Math.max(1, Math.round(rect.height));
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    context.clearRect(0, 0, width, height);

    const middle = height / 2;
    const total = durationRef.current;
    const data = peaksRef.current;
    const light = document.documentElement.dataset.theme === "light";
    const idle = light ? "rgba(100, 116, 139, 0.42)" : WAVE_IDLE;
    const grid = light
      ? "rgba(100, 116, 139, 0.16)"
      : "rgba(148, 163, 184, 0.12)";
    const baseline = light
      ? "rgba(100, 116, 139, 0.28)"
      : "rgba(148, 163, 184, 0.2)";

    context.strokeStyle = grid;
    context.lineWidth = 1;
    for (const fraction of [0.25, 0.5, 0.75]) {
      const x = Math.round(width * fraction) + 0.5;
      context.beginPath();
      context.moveTo(x, 0);
      context.lineTo(x, height);
      context.stroke();
    }

    if (data && data.length > 0) {
      drawWaveform(context, data, width, height, idle);
      const played =
        total > 0 ? Math.min(width, (timeRef.current / total) * width) : 0;
      if (played > 0) {
        context.save();
        context.beginPath();
        context.rect(0, 0, played, height);
        context.clip();
        drawWaveform(context, data, width, height, colorRef.current);
        context.restore();
      }
    } else {
      context.fillStyle = light
        ? "rgba(100, 116, 139, 0.3)"
        : "rgba(148, 163, 184, 0.22)";
      context.fillRect(0, middle - 1, width, 2);
    }

    context.strokeStyle = baseline;
    context.lineWidth = 1;
    context.beginPath();
    context.moveTo(0, middle + 0.5);
    context.lineTo(width, middle + 0.5);
    context.stroke();

    if (total > 0) {
      const x = Math.round((timeRef.current / total) * width) + 0.5;
      context.save();
      context.strokeStyle = light
        ? "rgba(22, 32, 46, 0.9)"
        : "rgba(255, 255, 255, 0.95)";
      context.lineWidth = 1.5;
      context.shadowColor = colorRef.current;
      context.shadowBlur = 6;
      context.beginPath();
      context.moveTo(x, 2);
      context.lineTo(x, height - 2);
      context.stroke();
      context.restore();
    }

    if (hoverRef.current != null && total > 0) {
      const x = Math.round(hoverRef.current * width) + 0.5;
      context.save();
      context.strokeStyle = light
        ? "rgba(22, 32, 46, 0.38)"
        : "rgba(232, 235, 242, 0.38)";
      context.lineWidth = 1;
      context.setLineDash([3, 3]);
      context.beginPath();
      context.moveTo(x, 0);
      context.lineTo(x, height);
      context.stroke();
      context.restore();
    }

    if (scrubRef.current != null && total > 0) {
      const x = Math.round(scrubRef.current * width) + 0.5;
      context.strokeStyle = light ? "rgba(22, 32, 46, 0.95)" : "#ffffff";
      context.lineWidth = 1.5;
      context.beginPath();
      context.moveTo(x, 0);
      context.lineTo(x, height);
      context.stroke();
    }
  }, []);

  const stopLoop = useCallback(() => {
    if (rafRef.current != null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const loop = useCallback(() => {
    const clock = audioRefs.current.get(clockName);
    if (!clock) return;
    const current = clock.currentTime;
    timeRef.current = current;
    drawWave();
    // Check the score bar every frame so the highlight switches on the real
    // bar boundary; keep only the numeric time label throttled.
    onTimeRef.current?.(current);
    const now = performance.now();
    if (now - lastUiRef.current > 120) {
      lastUiRef.current = now;
      setDisplayTime(current);
    }
    if (!clock.paused && !clock.ended) {
      rafRef.current = requestAnimationFrame(loop);
    } else {
      rafRef.current = null;
      setPlaying(false);
    }
  }, [clockName, drawWave]);

  const startLoop = useCallback(() => {
    stopLoop();
    lastUiRef.current = 0;
    rafRef.current = requestAnimationFrame(loop);
  }, [loop, stopLoop]);

  const pause = useCallback(() => {
    audioRefs.current.forEach((element) => element.pause());
    setPlaying(false);
    stopLoop();
  }, [stopLoop]);

  const seek = useCallback(
    (seconds: number) => {
      const total = durationRef.current;
      const next = Math.max(0, Math.min(seconds, total > 0 ? total : seconds));
      audioRefs.current.forEach((element) => {
        try {
          element.currentTime = next;
        } catch {
          // Metadata may not be ready yet; the next sync pass will catch up.
        }
      });
      timeRef.current = next;
      setDisplayTime(next);
      drawWave();
      onSeekRef.current?.(next);
    },
    [drawWave],
  );

  const startPlayback = useCallback(async () => {
    const clock = audioRefs.current.get(clockName);
    if (!clock) return;
    if (durationRef.current > 0 && timeRef.current >= durationRef.current - 0.05) {
      timeRef.current = 0;
    }
    audioRefs.current.forEach((element) => {
      if (
        Number.isFinite(element.duration) &&
        element.duration > 0 &&
        Math.abs(element.currentTime - timeRef.current) > 0.05
      ) {
        element.currentTime = timeRef.current;
      }
    });
    onPlayRef.current();
    const results = await Promise.allSettled(
      Array.from(audioRefs.current.values()).map((element) => element.play()),
    );
    if (results.length > 0 && results.every((result) => result.status === "rejected")) {
      setPlaying(false);
      return;
    }
    setPlaying(true);
    startLoop();
  }, [clockName, startLoop]);

  const togglePlay = useCallback(() => {
    if (playingRef.current) {
      pause();
      return;
    }
    void startPlayback();
  }, [pause, startPlayback]);

  useImperativeHandle(ref, () => ({ pause, togglePlay }), [pause, togglePlay]);

  // Keep the mixer in sync with each track's volume/mute state. Mute is a
  // near-silent volume instead of the `muted` property: muted elements start
  // their clock about 0.3s earlier than audible ones, which is what forced the
  // old periodic seek loop and produced clicks. All tracks now stay on the
  // same audio clock, so mute/unmute never needs a seek.
  useEffect(() => {
    for (const stem of stems) {
      const element = audioRefs.current.get(stem.name);
      const pref = mix.tracks[stem.name];
      if (!element || !pref) continue;
      const level = Math.min(1, Math.max(0, pref.volume / 100));
      const silent = pref.muted || hiddenNames.has(stem.name);
      element.muted = false;
      element.volume = silent ? MUTE_VOLUME : Math.max(MUTE_VOLUME, level);
    }
  }, [hiddenNames, mix.tracks, stems]);

  // Hidden tracks no longer have a strip, so keep the waveform on a visible
  // one instead of showing controls nobody can reach.
  useEffect(() => {
    if (visibleStems.length === 0) return;
    if (visibleStems.some((stem) => stem.name === selected)) return;
    const next =
      visibleStems.find((stem) => stem.name === "bass") ?? visibleStems[0];
    setMix((current) =>
      current.selected === next.name
        ? current
        : { ...current, selected: next.name },
    );
  }, [selected, visibleStems]);

  // With every track hidden the whole bar disappears; stop the audio too.
  useEffect(() => {
    if (visibleStems.length > 0) return;
    pause();
  }, [pause, visibleStems.length]);

  useEffect(() => {
    try {
      localStorage.setItem(mixKey(jobId), JSON.stringify(mix));
    } catch {
      // Storage is best-effort.
    }
  }, [jobId, mix]);

  // Pull metadata once an audio element is ready; every stem shares the same
  // duration, so the first loaded one is enough for the shared timeline.
  useEffect(() => {
    const element =
      audioRefs.current.get(selected) ?? audioRefs.current.get(clockName);
    if (element && Number.isFinite(element.duration) && element.duration > 0) {
      durationRef.current = element.duration;
      setDuration(element.duration);
    }
  }, [selected, clockName, stems]);

  // Waveform peaks for the selected track only. Results are cached per stem so
  // switching back and forth does not decode the file again.
  useEffect(() => {
    if (!selected) {
      setPeaks(null);
      return;
    }
    const cacheKey = `${jobId}:${selected}`;
    const cached = peaksCache.current.get(cacheKey);
    if (cached) {
      setPeaks(cached);
      setWaveLoading(false);
      return;
    }
    let cancelled = false;
    setPeaks(null);
    setWaveLoading(true);
    void (async () => {
      try {
        const response = await fetch(`/api/projects/${jobId}/stems/${selected}`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const bytes = await response.arrayBuffer();
        const decoded = await decodeAudioForPeaks(bytes);
        const computed = computePeaks(decoded, WAVE_BUCKETS);
        peaksCache.current.set(cacheKey, computed);
        if (!cancelled) setPeaks(computed);
      } catch (error) {
        console.warn(`stem waveform failed: ${selected}`, error);
        if (!cancelled) setPeaks(null);
      } finally {
        if (!cancelled) setWaveLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [jobId, selected]);

  useEffect(() => {
    drawWave();
  }, [drawWave, peaks]);

  useEffect(() => {
    const host = waveRef.current;
    if (!host) return;
    const observer = new ResizeObserver(() => drawWave());
    observer.observe(host);
    drawWave();
    return () => observer.disconnect();
  }, [drawWave]);

  // Canvas colours depend on the theme, so redraw when it flips.
  useEffect(() => {
    const observer = new MutationObserver(() => drawWave());
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => observer.disconnect();
  }, [drawWave]);

  useEffect(() => {
    // Defer the actual media release to the next task. React.StrictMode runs
    // effect cleanup + setup once right after mount; releasing synchronously
    // there would strip src from the still-mounted <audio> elements. A real
    // unmount never runs setup again, so the timer stays pending and aborts
    // every media request (freeing the browser's HTTP/1.1 connections).
    if (releaseTimerRef.current != null) {
      window.clearTimeout(releaseTimerRef.current);
      releaseTimerRef.current = null;
    }
    return () => {
      const elements = Array.from(audioRefs.current.values());
      releaseTimerRef.current = window.setTimeout(() => {
        releaseTimerRef.current = null;
        elements.forEach(releaseAudioElement);
        audioRefs.current.clear();
      }, 0);
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  const waveFraction = useCallback((clientX: number) => {
    const rect = waveRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return 0;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  }, []);

  const updateHover = (clientX: number) => {
    if (durationRef.current <= 0) return;
    const fraction = waveFraction(clientX);
    hoverRef.current = fraction;
    setHover({ fraction, time: fraction * durationRef.current });
    drawWave();
  };

  const clearHover = () => {
    if (hoverRef.current == null) return;
    hoverRef.current = null;
    setHover(null);
    drawWave();
  };

  const onWaveKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const total = durationRef.current;
    if (total <= 0) return;
    let next: number | null = null;
    if (event.key === "ArrowRight") next = timeRef.current + 5;
    else if (event.key === "ArrowLeft") next = timeRef.current - 5;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = total;
    if (next == null) return;
    event.preventDefault();
    seek(next);
  };

  const onWavePointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (durationRef.current <= 0 || event.button !== 0 || !event.isPrimary) return;
    event.preventDefault();
    event.currentTarget.focus({ preventScroll: true });
    event.currentTarget.setPointerCapture(event.pointerId);
    wasPlayingRef.current = playingRef.current;
    if (playingRef.current) pause();
    const fraction = waveFraction(event.clientX);
    hoverRef.current = null;
    setHover(null);
    setScrub({ fraction, time: fraction * durationRef.current });
    scrubRef.current = fraction;
    drawWave();
  };

  const onWavePointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) {
      updateHover(event.clientX);
      return;
    }
    const fraction = waveFraction(event.clientX);
    setScrub({ fraction, time: fraction * durationRef.current });
    scrubRef.current = fraction;
    drawWave();
  };

  const onWavePointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    event.currentTarget.releasePointerCapture(event.pointerId);
    const fraction = waveFraction(event.clientX);
    const target = fraction * durationRef.current;
    setScrub(null);
    scrubRef.current = null;
    seek(target);
    updateHover(event.clientX);
    if (wasPlayingRef.current) void startPlayback();
    wasPlayingRef.current = false;
  };

  const onWavePointerCancel = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    // A cancelled gesture (OS interruption / lost capture) aborts the scrub:
    // do not commit a seek or resume playback from an arbitrary position.
    event.currentTarget.releasePointerCapture(event.pointerId);
    setScrub(null);
    scrubRef.current = null;
    wasPlayingRef.current = false;
    clearHover();
    drawWave();
  };

  const onWavePointerLeave = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) return;
    clearHover();
  };

  const updateTrack = (name: string, patch: Partial<TrackPref>) => {
    setMix((current) => ({
      ...current,
      tracks: {
        ...current.tracks,
        [name]: { ...current.tracks[name], ...patch },
      },
    }));
  };

  const selectTrack = (name: string) => {
    setMix((current) =>
      current.selected === name ? current : { ...current, selected: name },
    );
  };

  const selectedStem = visibleStems.find((stem) => stem.name === selected);

  const revealSelected = async () => {
    if (!selected || revealing) return;
    setRevealing(true);
    try {
      const res = await fetch(`/api/projects/${jobId}/reveal`, {
        method: "POST",
      });
      if (!res.ok) {
        const text = await res.text().catch(() => "");
        let detail = text;
        try {
          const data = JSON.parse(text) as { detail?: unknown };
          if (typeof data?.detail === "string") detail = data.detail;
        } catch {
          // Not JSON; fall back to the raw response body.
        }
        throw new Error(detail || `HTTP ${res.status}`);
      }
    } catch (e) {
      onError?.(
        `打开分轨文件夹失败：${e instanceof Error ? e.message : String(e)}`,
      );
    } finally {
      setRevealing(false);
    }
  };

  if (visibleStems.length === 0) return null;

  return (
    <section className="stem-bar" aria-label="分轨试听">
      <div
        className="stem-channels"
        role="group"
        aria-label="轨道"
        style={{ "--stem-count": visibleStems.length } as CSSProperties}
      >
        {visibleStems.map((stem) => {
          const pref = mix.tracks[stem.name] ?? { volume: 100, muted: false };
          return (
            <div
              key={stem.name}
              className={`stem-channel ${selected === stem.name ? "is-selected" : ""} ${
                pref.muted ? "is-muted" : ""
              }`}
            >
              <div className="stem-channel-head">
                <span
                  className="stem-dot"
                  style={{ background: STEM_COLORS[stem.name] ?? WAVE_COLOR }}
                  aria-hidden="true"
                />
                <button
                  type="button"
                  className="stem-name"
                  aria-pressed={selected === stem.name}
                  title={`查看${stem.label}波形`}
                  onClick={() => selectTrack(stem.name)}
                >
                  {stem.label}
                </button>
                <StemMute
                  muted={pref.muted}
                  label={stem.label}
                  onToggle={() => updateTrack(stem.name, { muted: !pref.muted })}
                />
              </div>
              <StemVolume
                value={pref.volume}
                label={stem.label}
                onChange={(value) => updateTrack(stem.name, { volume: value })}
              />
            </div>
          );
        })}
      </div>

      <div className="stem-player">
        <button
          type="button"
          className={`stem-play ${playing ? "is-playing" : ""}`}
          title={playing ? "暂停分轨试听" : "播放分轨试听"}
          aria-label={playing ? "暂停分轨试听" : "播放分轨试听"}
          onClick={togglePlay}
        >
          {playing ? (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M8 5.2v13.6L19 12z" />
            </svg>
          )}
        </button>

        <div
          ref={waveRef}
          className={`stem-wave ${waveLoading ? "is-loading" : ""}`}
          role="slider"
          tabIndex={0}
          aria-label={`${selectedLabel}波形，拖动或方向键调整进度`}
          aria-valuemin={0}
          aria-valuemax={Math.round(duration)}
          aria-valuenow={Math.round(displayTime)}
          aria-valuetext={`${formatTime(displayTime)} / ${formatTime(duration)}`}
          onPointerDown={onWavePointerDown}
          onPointerMove={onWavePointerMove}
          onPointerUp={onWavePointerUp}
          onPointerCancel={onWavePointerCancel}
          onPointerLeave={onWavePointerLeave}
          onKeyDown={onWaveKeyDown}
        >
          <canvas ref={canvasRef} aria-hidden="true" />
          <div className="stem-wave-top">
            <span className="stem-wave-name">
              <span
                className="stem-dot"
                style={{ background: selectedColor }}
                aria-hidden="true"
              />
              {selectedLabel}
            </span>
            <span className="stem-time">
              <b>{formatTime(displayTime)}</b>
              <i>/</i>
              {formatTime(duration)}
            </span>
          </div>
          {scrub && (
            <span
              className="stem-scrub-time"
              style={{
                left: `clamp(22px, ${scrub.fraction * 100}%, calc(100% - 22px))`,
              }}
              aria-hidden="true"
            >
              {formatTime(scrub.time)}
            </span>
          )}
          {hover && !scrub && (
            <span
              className="stem-scrub-time is-hover"
              style={{
                left: `clamp(22px, ${hover.fraction * 100}%, calc(100% - 22px))`,
              }}
              aria-hidden="true"
            >
              {formatTime(hover.time)}
            </span>
          )}
        </div>

        <span className="stem-player-divider" aria-hidden="true" />

        {selectedStem && (
          <button
            type="button"
            className="stem-reveal"
            onClick={() => void revealSelected()}
            disabled={revealing}
            aria-label="打开分轨文件夹"
            title="打开分轨文件夹"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M3.5 7.5a2 2 0 0 1 2-2h3.2l1.8 2h6a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2z" />
              <circle cx="12" cy="12.2" r="2.1" />
              <path d="m13.8 14 1.9 1.9" />
            </svg>
            <span className="stem-reveal-label">文件夹</span>
            <span className="stem-tip" role="tooltip">
              打开分轨文件夹
            </span>
          </button>
        )}
      </div>

      <div className="stem-audio-pool" aria-hidden="true">
        {stems.map((stem) => (
          <audio
            key={stem.name}
            data-stem={stem.name}
            ref={attachAudio}
            src={`/api/projects/${jobId}/stems/${stem.name}`}
            // Only fetch metadata up front. preload="auto" downloads all four
            // stems at once (tens of MB) and can saturate Chrome's per-host
            // connection pool, blocking /gp and /stems when switching projects.
            preload="metadata"
            onLoadedMetadata={() => {
              const element = audioRefs.current.get(stem.name);
              if (
                element &&
                (stem.name === selected || stem.name === clockName) &&
                Number.isFinite(element.duration) &&
                element.duration > 0
              ) {
                durationRef.current = element.duration;
                setDuration(element.duration);
              }
            }}
            onEnded={() => {
              if (stem.name === clockName) {
                audioRefs.current.forEach((element) => element.pause());
                setPlaying(false);
                stopLoop();
              }
            }}
          />
        ))}
      </div>
    </section>
  );
});

export default StemMixer;
