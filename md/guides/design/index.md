# Design

When: any UI work that adds or changes screens or components.

## First
- Run `python3 <apec>/controls/apec_design.py sync` (`<apec>` is the APEC checkout; in the installed skill, `controls/apec_design.py` relative to the APEC root).
- It brings the reference clones in `~/Apec Design` up to date.
- If it reports offline, continue with the local copy and tell the user how old it is.

## Library folder
- Read-only reference clones: `shadcn-ui`, `base-ui`, `radix-primitives`, `react-aria`, `magicui`, `rareui`, `sonner`, `vaul`.
- Also: `emil-skills`, `taste-skill`, `impeccable`, `swiftui-pro`, `react-native-reusables`.
- Read component source and examples there.
- Never edit the folder or copy it into a project.
- Projects install libraries from npm with the library's own CLI, at the current version.

## Rules
- An existing project keeps its component library. Never add a second one.
- Prefer proven, accessible library components over hand-made ones: keyboard, focus and ARIA come built in.

## Design skills
- References, not installed. Read a `SKILL.md` on demand, only the one the task needs.
- Emil Kowalski: `~/Apec Design/emil-skills/skills/<name>/SKILL.md`. Pick `<name>` by job:
  - Choosing a library: `pick-ui-library`.
  - Animation: `animate`, `choreograph`, `improve-animations`, `review-animations`.
  - More animation: `remove-animations`, `animation-performance`, `animation-vocabulary`, `find-animation-opportunities`.
  - Gestures: `gestures`. Layout shift: `fix-layout-shift`. Stress-test a UI: `break-ui`.
  - Taste and design engineering: `learn-taste`, `emil-design-eng`, `ask-emil`.
  - Quick prototypes: `prototype`.
  - Native feel: `mobile-native`, `apple-design`, `write-swift`, `animate-expo`.
  - Sonner questions: `ask-sonner`.
- Taste Skill (avoid a generic, templated "AI look"): `~/Apec Design/taste-skill/skills/taste-skill/SKILL.md`.
- Impeccable (design, critique, audit, polish a frontend; design systems in `DESIGN.md`): `~/Apec Design/impeccable/skill/SKILL.src.md`.
- `frontend-design` skill, when the host lists it: aesthetic direction and typography for new UI.

## House style
- `~/Apec Design/camionly/` holds the user's own design system (read its README first).
- When a project has no design of its own, follow it. Never copy its brand name or logos into another product.
- If the folder is missing, skip this. (`apec_design.py sync` does not manage this folder.)

## Link-only libraries
- Aceternity UI (<https://ui.aceternity.com>): paid license per item.
- 21st.dev (<https://21st.dev>): community marketplace.
- No local copy. When a task needs one, read the site itself (web fetch), for that task only.
- Check each component's license before using it.

## Route
- React web: [web](web.md).
- Swift and React Native: [mobile](mobile.md).
- Other stacks: follow the project's UI kit and the [stack guide](../coding/workflow.md).
