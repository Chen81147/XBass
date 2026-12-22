import { useId } from "react";

function useIconIds(prefix: string) {
  const raw = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  return (name: string) => `${prefix}-${raw}-${name}`;
}

/** Custom-drawn italic X: two constant-width folded strokes with outward wing tips. */
const X_STROKE_PATHS = [
  "M 157.6 162 H 283.6 L 740.4 862 H 866.4",
  "M 989.6 162 H 863.6 L 160.4 862 H 34.4",
];

type BrandIconProps = {
  className?: string;
};

/** iOS-style blue glass tile with a frosted ice X, white BASS wordmark and gold streaks. */
function BrandIcon({ className, prefix }: BrandIconProps & { prefix: string }) {
  const id = useIconIds(prefix);
  return (
    <svg
      className={className}
      viewBox="0 0 1024 1024"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <clipPath id={id("clip")}>
          <rect width="1024" height="1024" rx="224" />
        </clipPath>

        <linearGradient id={id("base")} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#74C9FF" />
          <stop offset="0.45" stopColor="#44A2FF" />
          <stop offset="1" stopColor="#2A72E8" />
        </linearGradient>

        <filter id={id("blur90")} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="90" />
        </filter>
        <filter id={id("blur40")} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="40" />
        </filter>
        <filter id={id("blur22")} x="-40%" y="-40%" width="180%" height="180%">
          <feGaussianBlur stdDeviation="22" />
        </filter>
        <filter id={id("blur14")} x="-40%" y="-40%" width="180%" height="180%">
          <feGaussianBlur stdDeviation="14" />
        </filter>
        <filter id={id("blur6")} x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="6" />
        </filter>

        <radialGradient id={id("vignette")} cx="0.5" cy="0.42" r="0.75">
          <stop offset="0.58" stopColor="#0E3F9E" stopOpacity="0" />
          <stop offset="1" stopColor="#0E3F9E" stopOpacity="0.30" />
        </radialGradient>

        <linearGradient
          id={id("xglass")}
          gradientUnits="userSpaceOnUse"
          x1="110"
          y1="120"
          x2="900"
          y2="900"
        >
          <stop offset="0" stopColor="#DBEEFF" stopOpacity="0.72" />
          <stop offset="0.15" stopColor="#B4DCFF" stopOpacity="0.64" />
          <stop offset="0.30" stopColor="#8BC6FF" stopOpacity="0.58" />
          <stop offset="0.39" stopColor="#FFFFFF" stopOpacity="0.86" />
          <stop offset="0.45" stopColor="#8BC4FF" stopOpacity="0.62" />
          <stop offset="0.65" stopColor="#6FAFFF" stopOpacity="0.66" />
          <stop offset="0.82" stopColor="#F0F8FF" stopOpacity="0.84" />
          <stop offset="0.92" stopColor="#9ECBFF" stopOpacity="0.64" />
          <stop offset="1" stopColor="#6AA4F0" stopOpacity="0.68" />
        </linearGradient>

        <linearGradient
          id={id("textglass")}
          gradientUnits="userSpaceOnUse"
          x1="0"
          y1="292"
          x2="0"
          y2="606"
        >
          <stop offset="0" stopColor="#FFFFFF" />
          <stop offset="0.35" stopColor="#F6FBFF" />
          <stop offset="0.72" stopColor="#FFFFFF" />
          <stop offset="0.90" stopColor="#D9EAFF" />
          <stop offset="1" stopColor="#B9D4FA" />
        </linearGradient>
        <linearGradient
          id={id("textsheen")}
          gradientUnits="userSpaceOnUse"
          x1="0"
          y1="292"
          x2="0"
          y2="606"
        >
          <stop offset="0" stopColor="#FFFFFF" stopOpacity="0.95" />
          <stop offset="0.14" stopColor="#FFFFFF" stopOpacity="0.30" />
          <stop offset="0.26" stopColor="#FFFFFF" stopOpacity="0" />
        </linearGradient>

        <linearGradient
          id={id("streakgrad")}
          gradientUnits="userSpaceOnUse"
          x1="0"
          y1="634"
          x2="0"
          y2="724"
        >
          <stop offset="0" stopColor="#FFF0A6" />
          <stop offset="0.25" stopColor="#FFD23F" />
          <stop offset="0.62" stopColor="#FFB21C" />
          <stop offset="1" stopColor="#F08A00" />
        </linearGradient>

        <filter id={id("grain")} x="0" y="0" width="100%" height="100%">
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.8"
            numOctaves="2"
            seed="7"
            stitchTiles="stitch"
          />
          <feColorMatrix type="saturate" values="0" />
        </filter>
      </defs>

      <g clipPath={`url(#${id("clip")})`}>
        <rect width="1024" height="1024" fill={`url(#${id("base")})`} />
        <g filter={`url(#${id("blur90")})`}>
          <circle cx="230" cy="180" r="340" fill="#BDE7FF" opacity="0.62" />
          <circle cx="760" cy="800" r="380" fill="#124FC4" opacity="0.38" />
          <circle cx="820" cy="220" r="260" fill="#9BDDFF" opacity="0.34" />
        </g>
        <rect width="1024" height="1024" fill={`url(#${id("vignette")})`} />

        <g transform="translate(0 26)" filter={`url(#${id("blur22")})`} opacity="0.36">
          <g fill="none" stroke="#002B7A" strokeWidth="108" strokeLinejoin="miter">
            {X_STROKE_PATHS.map((d) => (
              <path key={d} d={d} />
            ))}
          </g>
        </g>
        <g
          fill="none"
          stroke="#7CC6FF"
          strokeOpacity="0.42"
          strokeWidth="113"
          strokeLinejoin="miter"
          filter={`url(#${id("blur6")})`}
        >
          {X_STROKE_PATHS.map((d) => (
            <path key={d} d={d} />
          ))}
        </g>
        <g
          fill="none"
          stroke="#FFFFFF"
          strokeOpacity="0.86"
          strokeWidth="108"
          strokeLinejoin="miter"
        >
          {X_STROKE_PATHS.map((d) => (
            <path key={d} d={d} />
          ))}
        </g>
        <g fill="none" stroke={`url(#${id("xglass")})`} strokeWidth="88" strokeLinejoin="miter">
          {X_STROKE_PATHS.map((d) => (
            <path key={d} d={d} />
          ))}
        </g>

        <g transform="translate(0 590) skewX(-10) translate(0 -590)">
          <text
            x="512"
            y="590"
            textAnchor="middle"
            fontFamily="'Helvetica Neue', Helvetica, Arial, sans-serif"
            fontSize="338"
            fontWeight="900"
            letterSpacing="-8"
            fill="#00327F"
            opacity="0.40"
            transform="translate(0 10)"
            filter={`url(#${id("blur14")})`}
          >
            BASS
          </text>
          <text
            x="512"
            y="590"
            textAnchor="middle"
            fontFamily="'Helvetica Neue', Helvetica, Arial, sans-serif"
            fontSize="338"
            fontWeight="900"
            letterSpacing="-8"
            fill={`url(#${id("textglass")})`}
          >
            BASS
          </text>
          <text
            x="512"
            y="590"
            textAnchor="middle"
            fontFamily="'Helvetica Neue', Helvetica, Arial, sans-serif"
            fontSize="338"
            fontWeight="900"
            letterSpacing="-8"
            fill={`url(#${id("textsheen")})`}
          >
            BASS
          </text>
        </g>

        <g
          fill="none"
          stroke="#FFC21A"
          strokeLinecap="round"
          opacity="0.42"
          filter={`url(#${id("blur14")})`}
        >
          <path d="M96 648 H 820" strokeWidth="22" />
          <path d="M250 700 H 948" strokeWidth="14" opacity="0.8" />
        </g>
        <g fill="none" stroke={`url(#${id("streakgrad")})`} strokeLinecap="round">
          <path d="M96 648 H 820" strokeWidth="20" strokeOpacity="1.0" />
          <path d="M250 700 H 948" strokeWidth="12" strokeOpacity="0.88" />
        </g>
        <g fill="none" stroke="#FFFBE6" strokeLinecap="round">
          <path d="M104 642 H 812" strokeWidth="4" strokeOpacity="0.86" />
          <path d="M256 695 H 940" strokeWidth="2.4" strokeOpacity="0.66" />
        </g>

        <rect
          width="1024"
          height="1024"
          filter={`url(#${id("grain")})`}
          opacity="0.05"
        />
        <ellipse
          cx="205"
          cy="128"
          rx="140"
          ry="64"
          fill="#FFFFFF"
          opacity="0.32"
          filter={`url(#${id("blur40")})`}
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
