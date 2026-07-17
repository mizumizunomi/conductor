# Conductor Workspace Override

This page override is authoritative for the application shell. Conductor is a desktop-class developer
workspace, not a marketing page, so the generated vibrant/block landing-page guidance in `MASTER.md`
does not apply here.

## Product character

- Style: graphite orchestration studio - quiet, precise, layered, dense without feeling cramped.
- Inspiration: native IDE hierarchy and command surfaces, not terminal cosplay or generic admin cards.
- Depth comes from subtle luminance, borders and inset highlights. Avoid large gradients and glass stacks.
- Amber identifies Claude/orchestration; cyan identifies Codex/execution; green means verified success.

## Tokens

| Role | Value |
|---|---|
| Canvas | `#08090C` |
| Panel | `#0C0F14` |
| Raised | `#171C25` |
| Border | `#1C222C` / `#2D3542` |
| Text | `#F1F4F8` |
| Muted | `#9AA5B5` |
| Claude / accent | `#F4B860` |
| Codex | `#54D2D9` |
| Success | `#4FD07A` |

Typography: IBM Plex Sans for product copy and hierarchy; JetBrains Mono only for code, paths,
shortcuts, telemetry and machine state.

## Interaction contract

- Primary navigation is available through visible controls and `Ctrl/Cmd+P` command palette.
- Sidebars are collapsible and preferences persist locally.
- 150-200ms color/opacity transitions; no layout-shifting scale effects.
- Every live state includes text or icon in addition to color.
- Provider capacity is always expressed as `% left`, with source, window state and reset time available in
  the Usage Inspector. Never infer or animate a fake number when provider data is unavailable.
- Capacity warnings begin at 25% and become critical at 10%. A warning may offer an explicit engine switch;
  it must never silently reroute work or change the Claude-orchestrator/Codex-executor responsibility model.
- Native selects declare a dark color scheme and explicit option foreground/background colors.
- Effort is engine-specific and rendered as a bounded native select, never as a shared numeric slider:
  Claude has six product profiles; Codex has five native reasoning levels. The adjacent single mode switch
  is Thinking for Claude and Fast for Codex, with explicit On/Off text in addition to color.
- Below 780px composer controls become a two-column grid; Workspace, Role and Effort span both columns so
  long agent labels cannot collide with adjacent controls.
- Minimum 44px touch targets at mobile breakpoints and visible keyboard focus everywhere.
- Reduced-motion preference disables non-essential transitions and pulse animations.
