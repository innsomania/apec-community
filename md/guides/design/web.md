# Design: React web

## Choice
- New React web UI: shadcn/ui.
- Its default base is Base UI (since 2026-07). Radix is still supported (`-b radix` in the shadcn CLI).
- Choose Base UI for new work unless the project already uses Radix.

## Install
- `npx shadcn@latest init`, then `npx shadcn@latest add <component>`.
- Components are copied into the project as source: check them in and adapt them there.
- Keep the project's theme tokens. Do not hard-code colors.

## Where to look in `~/Apec Design`
- Component examples: `shadcn-ui/apps/v4/examples/` (`base/`, `radix/`).
- Registry source: `shadcn-ui/apps/v4/registry/bases/` (`base/`, `radix/`).
- Base UI primitive behavior: `base-ui/packages/react/src/`.
- Radix primitive behavior: `radix-primitives/packages/react/`.

## Agent tools for shadcn
- MCP server: `npx shadcn@latest mcp init --client claude`. Only when the user asks: it changes host config.
- Docs index: <https://ui.shadcn.com/llms.txt>.

## Other libraries
- React Aria Components (Adobe, Apache-2.0): accessible headless alternative. Only if the project uses it or the user picks it.
  Source: `react-aria/packages/react-aria-components/src/`.
- Magic UI (MIT, shadcn-compatible registry): animated and marketing components. Install with the shadcn CLI as its docs say.
  Source: `magicui/apps/www/registry/`. Agent notes: `magicui/skills/magic-ui/SKILL.md`.
- RareUI, now named ShitUI (MIT + Commons Clause + Attribution: free to use, not to resell the components): animated components, shadcn registry `@shitui`. Install: `npx shadcn@latest add @shitui/<component>`.
  Source: `rareui/components/shitui/`.
- Toasts: Sonner, shadcn's toast component. Source: `sonner/src/`.
- Drawers: Vaul is unmaintained (README; last release 2025-10). Prefer the project's own drawer or Base UI's.
  Read `vaul/src/` only for an existing Vaul project.

## Official docs
- <https://ui.shadcn.com/docs>
- <https://base-ui.com>
- <https://www.radix-ui.com/primitives>
