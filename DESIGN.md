# Koku Design System — AC-2 (`Obsidian Amber Prism`)

> *"Carved in local obsidian. Shared across every agent."*

## Brand Mark

- **Primary Mark (`AC-2: Obsidian Amber Prism`)**: A chiseled obsidian stone `K` with a V-notch carved around a warm champagne-gold / molten amber diamond prism transitioning into smoked amethyst at its base facet, framed by twin warm-bronze architectural corner arcs.
- **Asset Manifest (`docs/brand/`)**:
  - `koku-mark.svg` / `koku-mark-dark.svg` — standalone mark for light/dark surfaces.
  - `koku-mark-small.svg` — simplified 16px/24px optical favicon (corner arcs omitted for legibility).
  - `koku-icon.svg` / `koku-icon-light.svg` — rounded-square app icons.
  - `koku-lockup.svg` / `koku-lockup-dark.svg` — horizontal mark + lowercase geometric `koku` wordmark.
  - `koku-social.svg` — 1200×630 social / README banner.

## Color Tokens

| Token | Dark Mode (Default) | Light Mode | Role |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#0b0b0e` | `#faf9f7` | Page / graph canvas background |
| `--bg-surface` | `#14151a` | `#ffffff` | Cards, stage columns, inspector drawers |
| `--border-subtle` | `#262730` | `#e4e2dd` | Hairline structural borders |
| `--border-accent` | `#9c8368` | `#a8937b` | Architectural corner-arc & warm-bronze accents |
| `--text-primary` | `#f5f2eb` | `#141417` | Primary headings & distilled memory text |
| `--text-muted` | `#9ca3af` | `#64615b` | Metadata, URNs, timestamps |
| `--accent-primary` | `#f59e0b` | `#d97706` | Primary action, active stage, molten kintsugi gold |
| `--accent-prism` | `#8b5cf6` | `#7c3aed` | Global Second Brain nodes & secondary prism accent |
| `--status-ok` | `#10b981` | `#059669` | Verified / `SUFFICIENT` / Token Savings pill |
| `--status-warn` | `#fbbf24` | `#b45309` | Active agent leases / pending approvals |
| `--status-block` | `#fb7185` | `#e11d48` | Blocked steps / `INSUFFICIENT` / `overrides` edge |

## UI & Security Principles

- Strict CSP: `default-src 'none'; script-src 'self'` — zero external CDNs or inline eval.
- Dark mode default matching local developer tooling; full WCAG AA contrast in both Light and Dark themes.
- Typography: system geometric sans (`Inter, system-ui, -apple-system, sans-serif`) for UI and `ui-monospace, SFMono-Regular, monospace` for URNs, commands, and token counters.
