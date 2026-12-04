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

## Official docs
- <https://ui.shadcn.com/docs>
- <https://base-ui.com>
- <https://www.radix-ui.com/primitives>
