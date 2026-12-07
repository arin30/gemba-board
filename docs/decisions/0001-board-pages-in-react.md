# 0001: Board pages in React with the Atlassian components

- Status: proposed
- Date: 2026-11-21
- Decided by: the project owner decided the direction on 2026-11-21. This record proposes the plan.

## Terms

- **React**: a JavaScript library that draws a page in the browser from data.
- **Atlassian components**: the open-source React components of the Atlassian Design System (https://atlassian.design). They are the npm packages `@atlaskit/*` (Apache License 2.0).
- **Server page**: a page that the board makes as HTML on the server. All board pages are server pages today.
- **JSON API**: routes that return data, not HTML. The board has no JSON API for its pages today.
- **Bundle**: the script file and the stylesheet file that a build tool makes from the React code.
- **Content Security Policy**: the response header that tells the browser which scripts and styles the page can load.

## Problem

The board follows the Atlassian Design System by hand. Pull requests #29 and #30 copy the look into one stylesheet. The board does not use the Atlassian components. Thus each menu, table, dialog and form control is our own code, and each Atlassian change is a manual copy.

The workspace owner wants the real components. The owner also wants pages that show new data without a reload, and a better backend. The owner does not want bloat.

Each person who uses the board is affected. Each contributor who changes a page is affected.

## What the trial showed

A trial page used the real components: page layout, top bar, side navigation, breadcrumbs, table, select, text field, checkbox, button, dialog, menu, message and progress tracker. The trial was not product code.

| Question | Result |
|---|---|
| Do the components build with a standard tool? | Yes. Vite 8 builds them. |
| Do they run under the board's Content Security Policy, with no change to it? | Yes. Chrome logged no violation. |
| Do the light theme, the dark theme, the open select and the dialog render correctly? | Yes, after one more build step (see below). |
| How large is the bundle for that page? | Script: 293 kB compressed (1,049 kB raw). Stylesheet: 28 kB compressed. |
| How large are a server page's script and stylesheet today? | Script: 8 kB compressed. Stylesheet: 11 kB compressed. |
| How large are the development dependencies? | About 270 npm packages, 173 MB on disk. The board ships only the bundle. |

The trial found three constraints:

1. The Atlassian packages ship their styles as many small rules. The build must sort these rules, or the page layout is wrong. The function `sort` of the package `@compiled/css` 2.0.0 sorts them. With the sort, the layout was correct. We did not find which rule causes the wrong layout.
2. The Atlassian packages accept React 18 only, not React 19.
3. The Atlassian icon files are in the CommonJS format. The file `package.json` must not set `"type": "module"`, or each icon fails at run time.

## Decision

We will move the board's pages to React with the Atlassian components. We will move them page by page, not in one step.

### Structure

- The React code is in a new folder, `main-gemba/ui/`. It uses React 18.3.1, TypeScript, Vite and the `@atlaskit/*` packages. Each version is exact in the lock file.
- The board (FastAPI) keeps each URL, the session cookie, the request-forgery token and the `Origin` check.
- For a moved page, the board sends one small HTML document that loads the bundle. The page gets its data from a JSON API route, for example `GET /api/departments`.
- A form on a moved page sends its data to a JSON API route. The route makes the same checks as the form route that it replaces.
- A response model (Pydantic) describes each JSON API route. A tool makes the TypeScript types from these models, so the two sides cannot disagree.
- Each React page gets its data again every 5 seconds while the page is visible, and React changes only the parts whose data changed. Data that changes must stay current by itself. The start code does this once for all pages.
- The sign-in page stays a server page with no script.
- The Content Security Policy does not change. The board ships no Atlassian font and no Atlassian logo.

### Rules that keep the code small

- No state library. A page keeps its data in React state.
- No routing library during the move. A link is a usual link, and the board decides the page from the URL.
- No chart library. The board calculates chart data as it does now, and the page draws the shapes.
- One file for each page. A shared file exists only when two pages use the same code.
- The pull request that moves a page deletes its template and its HTML tests. No page exists in two forms.

### Steps

1. **Base and one page.** Add `main-gemba/ui/`, the build, the CI job and the bundle in the wheel. Build the page shell (top bar, side navigation, account menu) from the Atlassian page layout, with data from `GET /api/shell`. Move Departments, because it is small (47 template lines) and has no form.
2. **Stop and measure.** See "Stopping rule".
3. Factory floor and work item. These pages have the most forms and the data that changes most.
4. Roadmap, history and search.
5. Measures, evaluation, improvements, signals, investigations and outages.
6. Operations, personal settings and factory talk.
7. Help. Then delete the server page shell, `board.js` and `console_style.html`. Then decide on navigation without a full page load.
   Decided on 2026-12-05: a link from one React page to a different React page changes the page in the same document (`ui/src/main.tsx`). A full page load shows an empty window until the script and the data arrive. A form, the search field and a page that the board makes keep the full page load.

Pull request #30 gives the server pages the same layout as the Atlassian page layout. Thus the moved pages and the server pages look the same during the move.

### Stopping rule

After step 1 is on the live board, we measure three things:

- The compressed script is 350 kB or less. A CI check holds this limit from then on.
- The first load of Departments on a phone is acceptable to the owner. Later loads use the browser cache.
- The owner reads the Departments page code and the JSON API route, and judges them easy to read.

If one of these fails, we revert step 1 and keep the server pages. The cost of that outcome is one pull request.

### What this costs

- **Bytes.** The first load is about 320 kB compressed, against about 19 kB today. The browser stores the bundle after the first load.
- **Script is necessary.** A server page works without script today. A moved page does not.
- **A build step.** CI and the host that builds the wheel need Node. Both have Node 18.19.1 today. Vite 8 needs Node 20.19 or later. Thus step 1 installs a newer Node on both. The repository gets a second language and about 270 development packages.
- **Readability.** A contributor must read Python and TypeScript to change a page. This is against the rule that readability comes first. The owner decided it for this case. The rules above limit the cost.
- **Tests.** About 809 checks in 27 test files read HTML text. Each check becomes a check on JSON data when its page moves. Each page with a form also gets a component test (Vitest with Testing Library).
- **Two page shells until the last step.** A moved page gets the React page shell. Each other page keeps the server page shell until step 7. Until then, a change to the menu, the search field or the account menu needs two edits. A test compares the menu links of the two shells, so that they do not become different.
- **Upgrades.** Atlassian makes these packages for its own products. Major versions are frequent (`@atlaskit/navigation-system` is at 12). The packages read Atlassian's internal feature switches and log one message in the browser console. We upgrade on purpose, not automatically.

### Options that we did not take

- **Keep the server pages with the hand-made styles** (pull requests #29 and #30). No bundle and no build step. But each component stays our code, and the pages stay static.
- **Move all pages in one step.** The board would have no working state for weeks, and a rollback would lose all the work.
- **Keep the built bundle in git.** The deploy would need no Node. But each change would add about 1 MB of unreadable files to the history.
- **A different component library.** The owner chose the Atlassian Design System.

## Packages and owners

Only `main-gemba` changes. The workspace owner holds the maintainer duty for it. `local-client-gemba` and `server-service-gemba` do not change.

## Compatibility

No row of [docs/compatibility.md](../compatibility.md) changes. The work ledger schema and the command API stay the same.

- A browser must run script to show a moved page.
- An installation from a wheel needs no Node, because the wheel holds the bundle.
- An installation from source needs Node to build the bundle. Step 1 sets the Node version.

## Rollback

Each step is a separate pull request, and a revert of it returns the server page. The board's data does not change in any step. Thus an installation returns to the previous release with the usual release switch and loses no accepted work.

## Acceptance checks

For step 1:

- `npm ci --ignore-scripts`, the type check and the build pass in CI on the self-hosted runner.
- `test_packaging.py` fails when the wheel does not hold the bundle.
- A pytest test reads `GET /api/shell` and `GET /api/departments` with synthetic data and checks the values. A reader without the "read" grant gets a refusal.
- The policy test still finds `script-src 'self'`, and the sign-in page still has no script.
- Chrome shows Departments from the built wheel in the light theme and the dark theme, at 1440px and 390px, with no console error from the policy.
- The size check holds the 350 kB limit.

## Not proven

- Use with the keyboard and with a screen reader.
- The load time on a phone through the real tunnel.
- That the style sort is the method that Atlassian recommends for Vite. It worked in the trial.
- The Atlassian table with as many rows as the board has.
- That the console message about feature switches can be removed.
