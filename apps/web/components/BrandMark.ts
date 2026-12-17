/**
 * The Chief of Staff mark as an SVG string: a planet with a tilted orbit and moon in a
 * deep-space tile. Generated from apps/desktop/src-tauri/icons/source.svg (keep them in step).
 * `prefix` makes the gradient ids unique when several marks are on one page.
 */
export function brandMarkSvg(prefix: string, size: number, glowClass = ""): string {
  const p = prefix.replace(/[^a-zA-Z0-9_-]/g, "");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="64 64 896 896" aria-hidden="true" focusable="false"><defs>
<radialGradient id="${p}sky" cx="0.34" cy="0.24" r="0.95">
<stop offset="0" stop-color="#3d55c4"/>
<stop offset="0.5" stop-color="#1a2266"/>
<stop offset="1" stop-color="#090c26"/>
</radialGradient>
<radialGradient id="${p}nebulaA" cx="0.5" cy="0.5" r="0.5">
<stop offset="0" stop-color="#8a6cff" stop-opacity="0.55"/>
<stop offset="1" stop-color="#8a6cff" stop-opacity="0"/>
</radialGradient>
<radialGradient id="${p}nebulaB" cx="0.5" cy="0.5" r="0.5">
<stop offset="0" stop-color="#2cc7f0" stop-opacity="0.35"/>
<stop offset="1" stop-color="#2cc7f0" stop-opacity="0"/>
</radialGradient>
<radialGradient id="${p}glow" cx="0.5" cy="0.5" r="0.5">
<stop offset="0.55" stop-color="#9fb4ff" stop-opacity="0.45"/>
<stop offset="1" stop-color="#9fb4ff" stop-opacity="0"/>
</radialGradient>
<radialGradient id="${p}planet" cx="0.38" cy="0.32" r="0.75">
<stop offset="0" stop-color="#ffffff"/>
<stop offset="0.3" stop-color="#d7e0ff"/>
<stop offset="0.7" stop-color="#7d95f2"/>
<stop offset="1" stop-color="#3a49b5"/>
</radialGradient>
<linearGradient id="${p}ring" x1="0" y1="0" x2="1" y2="0">
<stop offset="0" stop-color="#ffffff" stop-opacity="0.25"/>
<stop offset="0.5" stop-color="#ffffff" stop-opacity="0.95"/>
<stop offset="1" stop-color="#b9c8ff" stop-opacity="0.45"/>
</linearGradient>
<clipPath id="${p}tile"><rect x="64" y="64" width="896" height="896" rx="200"/></clipPath>
<clipPath id="${p}front"><rect x="0" y="530" width="1024" height="494"/></clipPath>
<clipPath id="${p}back"><rect x="0" y="0" width="1024" height="530"/></clipPath>
<radialGradient id="${p}moon" cx="0.35" cy="0.3" r="0.8">
<stop offset="0" stop-color="#ffffff"/>
<stop offset="1" stop-color="#b8c6ff"/>
</radialGradient>
</defs>
<rect x="64" y="64" width="896" height="896" rx="200" fill="url(#${p}sky)"/>
<g clip-path="url(#${p}tile)">
<ellipse cx="690" cy="330" rx="380" ry="260" fill="url(#${p}nebulaA)"/>
<ellipse cx="330" cy="760" rx="340" ry="220" fill="url(#${p}nebulaB)"/>
<g fill="#ffffff">
<circle cx="238" cy="236" r="11" opacity="0.9"/>
<circle cx="560" cy="178" r="6" opacity="0.6"/>
<circle cx="828" cy="716" r="8" opacity="0.7"/>
<circle cx="206" cy="592" r="6" opacity="0.55"/>
<circle cx="356" cy="842" r="7" opacity="0.5"/>
<circle cx="716" cy="862" r="5" opacity="0.5"/>
<circle cx="880" cy="420" r="5" opacity="0.5"/>
<path d="M772 214 L782 262 L830 272 L782 282 L772 330 L762 282 L714 272 L762 262 Z" opacity="0.95"/>
</g>
<circle cx="512" cy="530" r="230" fill="url(#${p}glow)" class="${glowClass}"/>
<g transform="rotate(-18 512 530)" clip-path="url(#${p}back)">
<ellipse cx="512" cy="530" rx="330" ry="96" fill="none" stroke="url(#${p}ring)" stroke-width="20"/>
</g>
<circle cx="512" cy="530" r="150" fill="url(#${p}planet)"/>
<g transform="rotate(-18 512 530)" clip-path="url(#${p}front)">
<ellipse cx="512" cy="530" rx="330" ry="96" fill="none" stroke="url(#${p}ring)" stroke-width="20"/>
<circle cx="677" cy="613" r="27" fill="url(#${p}moon)"/>
</g>
</g></svg>`;
}
