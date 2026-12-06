# Better Orders view (design)

## Why

The number of orders keeps growing. The Orders page shows each one as a tall card, so only a
few fit on screen, and editing opens a form at the top of the page. It should be easy to scan
dozens of orders, then click into one to edit it.

## Goals

- One compact row per order, ordered by what runs next.
- A separate full page per order, with its own link, for viewing and editing.

## Non-goals

- Grouping by project, bulk actions, run history, a calendar view.
- Changes to scheduling or dispatch behaviour. No backend changes are expected.

## Approaches

- **Side panel over the list:** keeps your place, matches tickets, less room for prompts.
- **Separate full page (chosen):** more room to write; you leave the list to look at an order.
- **Rows that expand in place:** ruled out, a full form inside the list shifts everything.

The list is ordered by what runs next (chosen over grouping by project).

## List: `/orders`

- Row: next run (Pacific), name, project, schedule in words (or "one-time"), last result.
  Clicking anywhere on the row opens the order. Rows stack on narrow screens.
- Filters: status, project, and text search over name and prompt.
- Status filter:
  - **Active** (default): enabled orders, soonest first, under a "Needs attention" group.
  - **Paused:** disabled orders that are not finished.
  - **Finished:** one-time orders that ran, were missed or were superseded, newest first.
  - **All**
- "Needs attention" uses the same rule as Home (`troubledOrders`), so the two agree.
- Filters and search live in the URL, so going back from an order restores them.
- Quick actions (run, pause, delete) move to the order page.

## Order page: `/orders/:id` and `/orders/new`

- Header: back link, name, state, next run, last run and result, Run now, Pause/Enable, Delete.
- Form: today's fields plus a **Project** dropdown (stored today but not shown). Picking a
  project fills the Discord channel with that project's thread, still editable.
- Prompt box is tall and resizable.
- Save stays on the page. Delete returns to the list. Creating goes to the new order's page.
- Leaving with unsaved changes through Back/Cancel, or closing the tab, asks first.
  Sidebar navigation does not (that would mean changing the app's router).
- A finished one-time order can be re-run by setting a new time, as today.
- A link to a deleted order says so and offers the way back.

## Also

- Home's order rows link to the specific order instead of the list.

## Left to the builder

- Component and file split (`Orders.tsx` should be broken up).
- Moving the page to react-query, as Tickets and Home already do.
- Tests for the sorting, filtering and grouping logic, following `lib/home.test.ts`.
