export type ShortcutAction =
  | "playPause"
  | "trackPlayPause"
  | "goToStart"
  | "speedDown"
  | "speedUp";

export type ShortcutMap = Record<ShortcutAction, string>;

export type ShortcutDef = {
  id: ShortcutAction;
  label: string;
  description: string;
  defaultKey: string;
};

export const SHORTCUT_DEFS: ShortcutDef[] = [
  {
    id: "playPause",
    label: "谱面播放 / 暂停",
    description: "切换乐谱播放与暂停",
    defaultKey: "Space",
  },
  {
    id: "trackPlayPause",
    label: "分轨试听播放 / 暂停",
    description: "切换分轨试听播放与暂停",
    defaultKey: "KeyT",
  },
  {
    id: "goToStart",
    label: "回到开头",
    description: "停止播放并把位置移回开头",
    defaultKey: "Home",
  },
  {
    id: "speedDown",
    label: "降低倍速",
    description: "在播放倍速档位中降低一档",
    defaultKey: "BracketLeft",
  },
  {
    id: "speedUp",
    label: "提高倍速",
    description: "在播放倍速档位中提高一档",
    defaultKey: "BracketRight",
  },
];

export const DEFAULT_SHORTCUTS: ShortcutMap = {
  playPause: "Space",
  trackPlayPause: "KeyT",
  goToStart: "Home",
  speedDown: "BracketLeft",
  speedUp: "BracketRight",
};

const MODIFIER_CODES = new Set([
  "AltLeft",
  "AltRight",
  "ControlLeft",
  "ControlRight",
  "MetaLeft",
  "MetaRight",
  "ShiftLeft",
  "ShiftRight",
  "CapsLock",
  "Fn",
  "FnLock",
]);

const MODIFIER_KEYS = new Set(["Shift", "Control", "Alt", "Meta"]);

const MODIFIERS = ["Meta", "Ctrl", "Alt", "Shift"];

const KEY_LABELS: Record<string, string> = {
  Space: "空格",
  Home: "Home",
  End: "End",
  PageUp: "PageUp",
  PageDown: "PageDown",
  ArrowUp: "↑",
  ArrowDown: "↓",
  ArrowLeft: "←",
  ArrowRight: "→",
  Enter: "回车",
  Backspace: "退格",
  Delete: "Delete",
  Insert: "Insert",
  BracketLeft: "[",
  BracketRight: "]",
  Comma: ",",
  Period: ".",
  Slash: "/",
  Backslash: "\\",
  Semicolon: ";",
  Quote: "'",
  Backquote: "`",
  Minus: "-",
  Equal: "=",
};

function isMacPlatform(): boolean {
  const platform =
    (typeof navigator !== "undefined" && (navigator.platform || navigator.userAgent)) || "";
  return /Mac|iPhone|iPad|iPod/i.test(platform);
}

function keyLabel(code: string): string {
  if (KEY_LABELS[code]) return KEY_LABELS[code];
  if (code.startsWith("Key")) return code.slice(3);
  if (code.startsWith("Digit")) return code.slice(5);
  if (/^F\d{1,2}$/.test(code)) return code;
  return code;
}

export function parseBinding(binding: string): { modifiers: string[]; code: string } | null {
  if (typeof binding !== "string" || !binding) return null;
  const parts = binding.split("+");
  const code = parts.pop();
  if (!code) return null;
  const modifiers: string[] = [];
  for (const part of parts) {
    if (!MODIFIERS.includes(part) || modifiers.includes(part)) return null;
    modifiers.push(part);
  }
  return { modifiers, code };
}

export function bindingFromKeyboardEvent(event: KeyboardEvent): string | null {
  if (!event.code || MODIFIER_CODES.has(event.code)) return null;
  const parts: string[] = [];
  if (event.metaKey) parts.push("Meta");
  if (event.ctrlKey) parts.push("Ctrl");
  if (event.altKey) parts.push("Alt");
  if (event.shiftKey) parts.push("Shift");
  parts.push(event.code);
  return parts.join("+");
}

export function isModifierKey(key: string): boolean {
  return MODIFIER_KEYS.has(key);
}

export function formatShortcut(binding: string): string {
  const parsed = parseBinding(binding);
  if (!parsed) return binding || "—";
  const mac = isMacPlatform();
  const labels: Record<string, string> = mac
    ? { Meta: "⌘", Ctrl: "⌃", Alt: "⌥", Shift: "⇧" }
    : { Meta: "Win", Ctrl: "Ctrl", Alt: "Alt", Shift: "Shift" };
  const ordered = MODIFIERS.filter((item) => parsed.modifiers.includes(item));
  const result = [...ordered.map((item) => labels[item]), keyLabel(parsed.code)];
  return result.join(mac ? "" : "+");
}

const RESERVED_PRIMARY = new Set([
  "KeyW",
  "KeyT",
  "KeyN",
  "KeyR",
  "KeyL",
  "KeyD",
  "KeyP",
  "KeyF",
  "KeyS",
  "KeyO",
  "KeyQ",
  "KeyH",
  "KeyM",
  "KeyJ",
  "Comma",
  "Digit1",
  "Digit2",
  "Digit3",
  "Digit4",
  "Digit5",
  "Digit6",
  "Digit7",
  "Digit8",
  "Digit9",
  "Digit0",
]);

const RESERVED_PRIMARY_SHIFT = new Set([
  "KeyT",
  "KeyN",
  "KeyR",
  "KeyW",
  "KeyI",
  "KeyJ",
  "KeyC",
  "KeyQ",
]);

const RESERVED_PLAIN = new Set(["F5", "F11", "F12"]);

export function validateShortcutBinding(binding: string): string | null {
  const parsed = parseBinding(binding);
  if (!parsed) return "无效的快捷键";
  const { modifiers, code } = parsed;
  const has = (modifier: string) => modifiers.includes(modifier);
  if (code === "Tab") return "Tab 键用于切换界面焦点，请换一个";
  if (code === "Escape") return "Esc 用于取消和关闭弹窗，请换一个";
  if (code === "Space" && (has("Meta") || has("Ctrl"))) {
    return "该组合可能被系统或输入法占用，请换一个";
  }
  if (has("Alt") && code === "F4") return "该组合用于关闭窗口，请换一个";
  if (RESERVED_PLAIN.has(code) && !has("Meta") && !has("Ctrl") && !has("Alt")) {
    return "该按键被浏览器占用，请换一个";
  }
  const primary = has("Meta") || has("Ctrl");
  if (primary && !has("Alt")) {
    if (code === "Tab") return "该组合用于切换标签页，请换一个";
    if (has("Shift")) {
      if (RESERVED_PRIMARY_SHIFT.has(code)) {
        return "该组合被浏览器占用，请换一个";
      }
    } else if (RESERVED_PRIMARY.has(code)) {
      return "该组合被浏览器占用，请换一个";
    }
  }
  return null;
}

export function normalizeShortcutMap(value: unknown): ShortcutMap {
  const next: ShortcutMap = { ...DEFAULT_SHORTCUTS };
  const raw =
    value && typeof value === "object" ? (value as Record<string, unknown>) : null;
  if (!raw) return next;
  const used = new Set<string>();
  const assigned = new Set<ShortcutAction>();
  for (const def of SHORTCUT_DEFS) {
    const candidate = raw[def.id];
    if (
      typeof candidate === "string" &&
      parseBinding(candidate) &&
      !used.has(candidate)
    ) {
      next[def.id] = candidate;
      used.add(candidate);
      assigned.add(def.id);
    }
  }
  for (const def of SHORTCUT_DEFS) {
    if (assigned.has(def.id)) continue;
    const fallback =
      !used.has(def.defaultKey)
        ? def.defaultKey
        : SHORTCUT_DEFS.find((item) => !used.has(item.defaultKey))?.defaultKey ??
          def.defaultKey;
    next[def.id] = fallback;
    used.add(fallback);
  }
  return next;
}
