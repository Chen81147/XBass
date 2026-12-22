import { useId } from "react";

const ICON_PALETTE = {
  bgStart: "#0E1116",
  bgEnd: "#07090C",
  text: "#F5F5F7",
  x: "#5AA2FF",
  xOpacity: 0.38,
  streak: "#FF9F0A",
  border: "#FFFFFF",
  borderOpacity: 0.1,
};

const STREAKS = [
  { d: "M96 648 H 820", width: 20, opacity: 1 },
  { d: "M250 700 H 948", width: 13, opacity: 0.8 },
  { d: "M70 752 H 520", width: 10, opacity: 0.6 },
  { d: "M690 782 H 880", width: 8, opacity: 0.45 },
];

function useGradientId(prefix: string): string {
  return `${prefix}-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

/** Custom-drawn italic X: two constant-width folded strokes with outward wing tips. */
const X_STROKE_PATHS = [
  "M 157.6 162 H 283.6 L 740.4 862 H 866.4",
  "M 989.6 162 H 863.6 L 160.4 862 H 34.4",
];

type BrandIconProps = {
  className?: string;
};

/** Giant scaffold X behind a full-width italic BASS wordmark with speed streaks. */
function BrandIcon({ className, prefix }: BrandIconProps & { prefix: string }) {
  const gradientId = useGradientId(`${prefix}-bg`);
  const clipId = useGradientId(`${prefix}-clip`);
  return (
    <svg
      className={className}
      viewBox="0 0 1024 1024"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <clipPath id={clipId}>
          <rect width="1024" height="1024" rx="224" />
        </clipPath>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={ICON_PALETTE.bgStart} />
          <stop offset="1" stopColor={ICON_PALETTE.bgEnd} />
        </linearGradient>
      </defs>
      <g clipPath={`url(#${clipId})`}>
        <rect width="1024" height="1024" fill={`url(#${gradientId})`} />
        <g
          stroke={ICON_PALETTE.x}
          strokeWidth="108"
          strokeLinejoin="miter"
          fill="none"
          opacity={ICON_PALETTE.xOpacity}
        >
          {X_STROKE_PATHS.map((d) => (
            <path key={d} d={d} />
          ))}
        </g>
        <g fill={ICON_PALETTE.text}>
          <g transform="translate(0 590) skewX(-10) translate(0 -590)">
            <text
              x="512"
              y="590"
              textAnchor="middle"
              fontFamily="'Helvetica Neue', Helvetica, Arial, sans-serif"
              fontSize="338"
              fontWeight="900"
              letterSpacing="-8"
              fill={ICON_PALETTE.text}
            >
              BASS
            </text>
          </g>
          <g stroke={ICON_PALETTE.streak} strokeLinecap="round" fill="none">
            {STREAKS.map((streak) => (
              <path
                key={streak.d}
                d={streak.d}
                strokeWidth={streak.width}
                strokeOpacity={streak.opacity}
              />
            ))}
          </g>
        </g>
        <rect
          x="3"
          y="3"
          width="1018"
          height="1018"
          rx="221"
          fill="none"
          stroke={ICON_PALETTE.border}
          strokeOpacity={ICON_PALETTE.borderOpacity}
          strokeWidth="6"
        />
      </g>
    </svg>
  );
}

/** Compact rounded-square mark for the top bar and setup screen (≤44px). */
export function BrandMark(props: BrandIconProps) {
  return <BrandIcon prefix="xb-mark" {...props} />;
}

/** Full XBass app icon used in About, favicons and packaged app icons. */
export function BrandAppIcon(props: BrandIconProps) {
  return <BrandIcon prefix="xb-app" {...props} />;
}
