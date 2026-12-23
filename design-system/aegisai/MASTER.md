# AegisAI — Workspace design system

Direction: Minimalism & Swiss Style for a professional Vietnamese AI workspace.
UI/UX Pro Max searches: `AI workspace SaaS professional --design-system --density 7`
and `minimalism Swiss dashboard --domain style`.

Use the verified app-shell structure and restrained blue SaaS palette. The central
workflow is a conversation, so the skill's generic table/filter recommendations
are adapted to the existing assistant, status panel and guidance pages.

## Semantic tokens

| Role | Value |
| --- | --- |
| Canvas | `#f6f8fc` |
| Surface | `#ffffff` |
| Foreground | `#17243d` |
| Secondary text | `#5d6b82` |
| Primary | `#2563eb` |
| Primary hover | `#1d4ed8` |
| Primary surface | `#eef4ff` |
| Border | `#e4e9f2` |
| Success | `#147553` |
| Warning | `#80521b` |
| Destructive | `#b03536` |

Use the existing CSS variables in `apps/web/app/globals.css` as the implementation
source of truth. All text, controls, cards and pages share these roles.

### Dark appearance

The selector offers Light, Dark and System. System is the default; an explicit
choice persists in `aegis-theme`. The head bootstrap sets `data-theme` before
hydration. Client subscriptions follow OS changes and cross-tab storage events
without remounting the workspace or changing chat state.

| Role | Dark value |
| --- | --- |
| Canvas | `#0b1220` |
| Surface | `#111c2e` |
| Foreground | `#e7eefb` |
| Secondary text | `#a6b4cc` |
| Primary text / focus | `#8ab4ff` |
| Primary button fill | `#2563eb` |
| Primary surface | `#172a48` |
| Border | `#29364c` |
| Success | `#74d9ad` |
| Warning | `#f4c877` |
| Destructive | `#ffa4a4` |

Filled primary controls retain white text on saturated blue; links use a lighter
blue in dark mode. Semantic tokens also cover guidance, notices, metadata,
scrollbars, disabled states and overlay surfaces, rather than inverting the page.

## Type, spacing and components

- System sans-serif: Segoe UI, system-ui, Arial; no remote font/build dependency.
- Body: 14–16px. Supporting text: 12–13px. Main heading: 28–32px. Welcome: 36–42px.
- Spacing: 4/8px rhythm; page gutters 32px desktop and 16–20px mobile.
- Sidebar: 248px desktop, themed surface with blue selected state; mobile drawer.
- Surfaces: 12–16px radius, fine borders; shallow elevation for the primary composer.
- Conversation stays dominant; session metadata and prompt tips are secondary.
- Lucide outline icons, native buttons/links, no decorative emoji or fake metrics.
- Desktop context panel collapses below 1100px. Text and controls must reflow at
  375, 768, 1024 and 1440px, including short viewports and increased text size.

## Interaction and boundaries

- Visible keyboard focus and labels; controls at least 44px where practical.
- Normal text targets 4.5:1 contrast; status always includes explanatory text.
- Short color/border transitions; respect reduced motion and avoid layout jumps.
- Preserve the existing form behavior, drafts, cancellation, retry, usage and notices.
- Ollama adapters, API/proxy contracts, readiness and recovery remain unchanged.
- No conversation persistence, fabricated citations, or new product capabilities.
