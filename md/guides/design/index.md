# Design

When: any UI work that adds or changes screens or components.

## First
- Run `python3 <apec>/controls/apec_design.py sync` (`<apec>` is the APEC checkout; in the installed skill, `controls/apec_design.py` relative to the APEC root).
- It brings the reference clones in `~/Apec Design` up to date.
- If it reports offline, continue with the local copy and tell the user how old it is.

## Library folder
- Read-only reference clones: `shadcn-ui`, `base-ui`, `radix-primitives`.
- Read component source and examples there.
- Never edit the folder or copy it into a project.
- Projects install libraries from npm with the library's own CLI, at the current version.

## Rules
- An existing project keeps its component library. Never add a second one.
- Prefer proven, accessible library components over hand-made ones: keyboard, focus and ARIA come built in.

## Route
- React web: [web](web.md).
- Other stacks: follow the project's UI kit and the [stack guide](../coding/workflow.md).
