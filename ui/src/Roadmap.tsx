// The Roadmap page: each request is a bar from its start day to its target day, in a group for each state.
// GET /api/roadmap gives the chart (roadmap_routes.py, api_roadmap). roadmap.py calculates each position, and this page
// draws the shapes. The chart fills the window below the page header and is the only part that scrolls.
import { useEffect, useRef, useState } from "react";
import type { CSSProperties, FormEvent, MouseEvent, PointerEvent } from "react";
import Badge from "@atlaskit/badge";
import Button from "@atlaskit/button/new";
import { DropdownItem, DropdownItemGroup } from "@atlaskit/dropdown-menu";
import { DropdownMenu } from "@atlaskit/dropdown-menu/dropdown-menu";
import Heading from "@atlaskit/heading";
import ChevronDownIcon from "@atlaskit/icon/core/chevron-down";
import ChevronRightIcon from "@atlaskit/icon/core/chevron-right";
import Lozenge from "@atlaskit/lozenge";
import { Box, Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";

// The width of the column of request names. It is narrow on a phone.
const NAMES = "clamp(132px, 28vw, 320px)";
const BAR = 24; // the height of a bar
const line = `1px solid ${token("color.border")}`;

const boards = { product: "Product roadmap", gemba: "Gemba process improvements" };
const zooms = { month: "Month", quarter: "Quarter", year: "Year" };
// The groups that start folded, until the reader opens them. The browser remembers each fold.
const FOLDS = "gemba-roadmap-folded";
const startFolded = ["parked", "deferred", "done"];

const barColors = {
  accent: { background: token("color.background.accent.blue.subtler"), borderColor: token("color.border.accent.blue") },
  waiting: { background: token("color.background.accent.yellow.subtler"), borderColor: token("color.border.accent.yellow") },
  blocked: { background: token("color.background.accent.red.subtler"), borderColor: token("color.border.accent.red") },
  ok: { background: token("color.background.accent.green.subtler"), borderColor: token("color.border.accent.green") },
  neutral: { background: token("color.background.accent.gray.subtler"), borderColor: token("color.border.accent.gray") },
};

// A cell of the names column. It stays at the left while the bars move below it.
const nameCell: CSSProperties = {
  position: "sticky",
  left: 0,
  zIndex: 2,
  flex: "none",
  width: NAMES,
  boxSizing: "border-box",
  padding: `${token("space.075")} ${token("space.150")}`,
  background: token("elevation.surface"),
  borderRight: line,
};
// A label that stays in view while its month or its bar starts to the left of the window.
const inView: CSSProperties = { position: "sticky", left: `calc(${NAMES} + ${token("space.100")})`, display: "inline-block" };

// A day as a count of days, to add days to it, and back to the form "2026-11-09".
const dayNumber = (day: string) => Date.parse(day) / 86400000;
const isoDay = (count: number) => new Date(count * 86400000).toISOString().slice(0, 10);
const plainDay = (day: string) =>
  new Date(day).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

// The board, the zoom, the search text and the finished work are in the address, so a reload keeps them.
// An empty value is the usual view. The page then gets its data again at once (main.tsx).
function show(change: Record<string, string>) {
  const query = new URLSearchParams(location.search);
  for (const [name, value] of Object.entries(change)) {
    if (value) query.set(name, value);
    else query.delete(name);
  }
  history.replaceState(null, "", location.pathname + (query.size ? `?${query}` : ""));
  dispatchEvent(new Event("refresh"));
}

type Dates = { start: string; target: string };

export default function Roadmap({ data }: { data: api.Roadmap }) {
  const scroller = useRef<HTMLDivElement>(null);
  const corner = useRef<HTMLDivElement>(null);
  const [search, setSearch] = useState(data.q);
  const [note, setNote] = useState("");
  const [folded, setFolded] = useState<string[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(FOLDS) ?? "null");
      return Array.isArray(saved) ? saved : startFolded;
    } catch {
      return startFolded;
    }
  });
  // The request whose date form is open, with the days that the reader typed. The 5-second refresh does not change them.
  const [editing, setEditing] = useState<({ id: number } & Dates) | null>(null);
  // The bar that the reader moved, at its new days. The bar stays there until the board sends the saved days.
  const [moved, setMoved] = useState<({ id: number; version: number } & Dates) | null>(null);
  // The drag in progress: the end that the reader holds, where the pointer started, and the days of the bar then and now.
  const drag = useRef<{ edge?: string; x0: number; from: Dates; to?: Dates } | null>(null);
  // True after a drag, so that the click at the end of the drag does not open the date form.
  const afterDrag = useRef(false);
  const pan = useRef<{ x0: number; y0: number; left: number; top: number } | null>(null);

  const first = dayNumber(data.first);
  const x = (day: string) => (Math.min(Math.max(dayNumber(day), first), dayNumber(data.last)) - first) * data.day;
  const rows = data.groups.flatMap((group) => group.rows);
  const editingRow = editing && rows.find((row) => row.id === editing.id);

  function goToToday() {
    const view = scroller.current!;
    const names = corner.current!.offsetWidth;
    view.scrollLeft = data.today_x - (view.clientWidth - names) / 4;
  }
  // The page opens with today in view, and each board and zoom does too.
  useEffect(goToToday, [data.board, data.zoom]);

  useEffect(() => {
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setEditing(null);
    };
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, []);

  function fold(state: string) {
    const next = folded.includes(state) ? folded.filter((name) => name !== state) : [...folded, state];
    setFolded(next);
    try {
      localStorage.setItem(FOLDS, JSON.stringify(next));
    } catch {
      // A browser that keeps nothing still folds the group until the reader leaves the page.
    }
  }

  // Sends the days of one request to the board, or removes them. The board makes the same checks as for each form.
  async function save(row: api.RoadmapRow, dates: Dates | null) {
    const body = new URLSearchParams({
      csrf: data.csrf,
      key: crypto.randomUUID(),
      version: String(row.version),
      ...(dates ?? { operation: "clear" }),
    });
    const answer = await fetch(`/api/work/${row.id}/schedule`, { method: "POST", body }).catch(() => null);
    if (answer?.ok && !answer.redirected) {
      setNote(dates ? `Saved. GF-${row.id}: ${plainDay(dates.start)} to ${plainDay(dates.target)}` : `Saved. GF-${row.id} has no dates now.`);
      setEditing(null);
    } else {
      const reason = answer && !answer.redirected ? (await answer.json().catch(() => ({}))).detail : null;
      setNote(reason ? `Not saved. ${reason}` : "Not saved. The board did not answer. Try again.");
      setMoved(null);
    }
    dispatchEvent(new Event("refresh"));
  }

  // A planner moves a bar by its middle and changes one date by an end. Touch scrolls the chart and does not drag.
  function dragStart(event: PointerEvent<HTMLAnchorElement>, row: api.RoadmapRow) {
    if (!data.can_plan || event.pointerType === "touch" || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { edge: (event.target as HTMLElement).dataset.edge, x0: event.clientX, from: { start: row.start!, target: row.target! } };
  }

  function dragMove(event: PointerEvent, row: api.RoadmapRow) {
    const held = drag.current;
    if (!held) return;
    const days = Math.round((event.clientX - held.x0) / data.day);
    const [start, target] = [dayNumber(held.from.start), dayNumber(held.from.target)];
    held.to = { start: isoDay(start + days), target: isoDay(target + days) };
    if (held.edge === "start") held.to = { start: isoDay(Math.min(start + days, target)), target: held.from.target };
    if (held.edge === "end") held.to = { start: held.from.start, target: isoDay(Math.max(target + days, start)) };
    setMoved({ id: row.id, version: row.version, ...held.to });
    setNote(`GF-${row.id}: ${plainDay(held.to.start)} to ${plainDay(held.to.target)}`);
  }

  function dragEnd(row: api.RoadmapRow) {
    const to = drag.current?.to;
    drag.current = null;
    if (!to) return;
    if (to.start === row.start && to.target === row.target) {
      setMoved(null);
      setNote("");
      return;
    }
    afterDrag.current = true;
    setTimeout(() => (afterDrag.current = false));
    save(row, to);
  }

  // A click on a bar or a name opens the date form for a planner. A click with a key held opens the item, as a link does.
  function openForm(event: MouseEvent, row: api.RoadmapRow) {
    if (afterDrag.current) return event.preventDefault();
    if (!data.can_plan || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    setEditing({ id: row.id, start: row.start ?? "", target: row.target ?? "" });
  }

  // A mouse wheel moves the chart only up and down. So a mouse also drags the chart by an empty place, to each side.
  function panStart(event: PointerEvent<HTMLDivElement>) {
    const onControl = (event.target as HTMLElement).closest("a, button, form");
    if (event.pointerType !== "mouse" || event.button !== 0 || onControl || event.target === event.currentTarget) return;
    pan.current = { x0: event.clientX, y0: event.clientY, left: event.currentTarget.scrollLeft, top: event.currentTarget.scrollTop };
  }

  function panMove(event: PointerEvent<HTMLDivElement>) {
    const held = pan.current;
    if (!held) return;
    const [dx, dy] = [event.clientX - held.x0, event.clientY - held.y0];
    // A small move is a click, for example on a day in the row of a request without dates.
    if (!afterDrag.current && Math.abs(dx) + Math.abs(dy) < 5) return;
    afterDrag.current = true;
    event.currentTarget.setPointerCapture(event.pointerId);
    event.currentTarget.style.cursor = "grabbing";
    event.currentTarget.scrollTo(held.left - dx, held.top - dy);
  }

  function panEnd(event: PointerEvent<HTMLDivElement>) {
    pan.current = null;
    event.currentTarget.style.cursor = "";
    setTimeout(() => (afterDrag.current = false));
  }

  // A click on a day in the row of a request without dates gives the request one week from that day.
  function place(event: MouseEvent<HTMLDivElement>, row: api.RoadmapRow) {
    if (afterDrag.current) return;
    const start = first + Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left) / data.day);
    save(row, { start: isoDay(start), target: isoDay(start + 6) });
  }

  function sendForm(event: FormEvent) {
    event.preventDefault();
    if (editing && editingRow) save(editingRow, { start: editing.start, target: editing.target });
  }

  return (
    <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column", position: "relative" }}>
      <Box paddingInline="space.300" paddingBlockEnd="space.150">
        <Inline space="space.150" rowSpace="space.100" alignBlock="center" shouldWrap>
          <DropdownMenu trigger={boards[data.board]} spacing="compact" shouldRenderToParent>
            <DropdownItemGroup>
              <DropdownItem isSelected={data.board === "product"} onClick={() => show({ board: "" })}>{boards.product}</DropdownItem>
              <DropdownItem isSelected={data.board === "gemba"} onClick={() => show({ board: "gemba" })}>{boards.gemba}</DropdownItem>
            </DropdownItemGroup>
          </DropdownMenu>
          <Inline space="space.050" alignBlock="center">
            <Text color="color.text.subtle">Zoom</Text>
            {(["month", "quarter", "year"] as const).map((zoom) => (
              <Button key={zoom} spacing="compact" isSelected={data.zoom === zoom} onClick={() => show({ zoom: zoom === "month" ? "" : zoom })}>
                {zooms[zoom]}
              </Button>
            ))}
          </Inline>
          <form role="search" onSubmit={(event) => { event.preventDefault(); show({ q: search.trim() }); }}>
            <Textfield
              type="search"
              isCompact
              width={180}
              maxLength={160}
              placeholder="Search"
              aria-label="Search"
              value={search}
              onChange={(event) => setSearch(event.currentTarget.value)}
            />
          </form>
          <Button spacing="compact" isSelected={data.done} onClick={() => show({ done: data.done ? "" : "1" })}>Show finished work</Button>
          <Button spacing="compact" onClick={goToToday}>Today</Button>
          {data.estimated_end && <Text color="color.text.subtle">Estimated end: {plainDay(data.estimated_end)}</Text>}
          <span role="status"><Text color="color.text.subtle">{note}</Text></span>
        </Inline>
      </Box>

      {/* The one scroll area. The time scale stays at the top, and the names stay at the left. */}
      <div
        ref={scroller}
        role="region"
        aria-label="Roadmap timeline"
        tabIndex={0}
        onPointerDown={panStart}
        onPointerMove={panMove}
        onPointerUp={panEnd}
        onPointerCancel={panEnd}
        style={{ flex: 1, minHeight: 120, overflow: "auto", borderTop: line, userSelect: "none" }}
      >
        <div style={{ position: "relative", width: `calc(${NAMES} + ${data.width}px)`, minWidth: "100%" }}>
          <div style={{ position: "sticky", top: 0, zIndex: 3, display: "flex", height: 52, background: token("elevation.surface"), borderBottom: line }}>
            <div ref={corner} style={nameCell} />
            <div style={{ position: "relative", flex: "none", width: data.width }}>
              {data.spans.map((span, index) => (
                <div key={span.x} style={{ position: "absolute", top: token("space.075"), left: span.x, width: (data.spans[index + 1]?.x ?? data.width) - span.x }}>
                  <span style={inView}><Text weight="semibold">{span.label}</Text></span>
                </div>
              ))}
              {data.ticks.map((tick) => (
                <span key={tick.x} style={{ position: "absolute", bottom: token("space.050"), left: tick.x, transform: "translateX(-50%)" }}>
                  <Text size="small" color="color.text.subtlest">{tick.label}</Text>
                </span>
              ))}
              <span
                style={{
                  position: "absolute",
                  bottom: token("space.025"),
                  left: data.today_x - 24,
                  width: 48,
                  textAlign: "center",
                  borderRadius: token("radius.small"),
                  background: token("color.background.brand.bold"),
                }}
              >
                <Text size="small" weight="semibold" color="color.text.inverse">{data.today_label}</Text>
              </span>
            </div>
          </div>

          {/* The guides lie below each row: the weekends or months, the start of each month, and today. */}
          <div aria-hidden hidden={data.groups.length === 0} style={{ position: "absolute", top: 0, bottom: 0, left: NAMES, width: data.width, pointerEvents: "none" }}>
            {data.shades.map((shade) => (
              <div key={shade.x} style={{ position: "absolute", top: 0, bottom: 0, left: shade.x, width: shade.width, background: token("color.background.neutral") }} />
            ))}
            {data.lines.map((left) => (
              <div key={left} style={{ position: "absolute", top: 0, bottom: 0, left, borderLeft: line }} />
            ))}
            <div style={{ position: "absolute", top: 0, bottom: 0, left: data.today_x - 1, width: 2, background: token("color.border.brand") }} />
          </div>

          {data.groups.map((group) => {
            const open = !folded.includes(group.state);
            return (
              <div key={group.state}>
                <div style={{ position: "relative", background: token("elevation.surface.sunken"), borderBottom: line }}>
                  <div style={{ position: "sticky", left: 0, width: "max-content", padding: token("space.050") }}>
                    <Button appearance="subtle" spacing="compact" iconBefore={open ? ChevronDownIcon : ChevronRightIcon} aria-expanded={open} onClick={() => fold(group.state)}>
                      {group.name} <Badge>{group.rows.length}</Badge>
                    </Button>
                  </div>
                </div>
                {open && group.rows.map((row) => {
                  const days = moved?.id === row.id && moved.version === row.version ? moved : row;
                  const colors = barColors[group.tone];
                  // One bar tells the plan and the work: the days planned now, the first plan when it moved, and the actual days.
                  const planMoved = row.planned_start && row.planned_target && (row.planned_start !== days.start || row.planned_target !== days.target);
                  const actualEnd = row.actual_end ? x(row.actual_end) + data.day : data.today_x;
                  const story =
                    (planMoved ? ` First plan: ${plainDay(row.planned_start!)} to ${plainDay(row.planned_target!)}.` : "") +
                    (row.actual_start ? ` Work: ${plainDay(row.actual_start)} to ${row.actual_end ? plainDay(row.actual_end) : "today, not completed"}.` : " Work not started.");
                  return (
                    <div key={row.id} style={{ display: "flex", minHeight: 40, borderBottom: line }}>
                      <div style={{ ...nameCell, display: "flex", flexDirection: "column", justifyContent: "center", gap: token("space.025") }}>
                        <div style={{ display: "flex", gap: token("space.100") }}>
                          <a href={`/work/${row.id}`} style={{ flex: "none" }}>GF-{row.id}</a>
                          <a
                            href={`/work/${row.id}`}
                            title={row.title}
                            onClick={(event) => openForm(event, row)}
                            style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: token("color.text") }}
                          >
                            {row.title}
                          </a>
                        </div>
                        {row.agent && <span><Lozenge>{row.agent}</Lozenge></span>}
                      </div>
                      {days.start && days.target ? (
                        <div style={{ position: "relative", flex: "none", width: data.width }}>
                          {planMoved && (
                            <div
                              data-part="first-plan"
                              style={{ position: "absolute", top: "50%", marginTop: -BAR / 2, left: x(row.planned_start!), width: x(row.planned_target!) + data.day - x(row.planned_start!), height: BAR, boxSizing: "border-box", border: `1px dashed ${token("color.border.bold")}`, borderRadius: token("radius.small") }}
                            />
                          )}
                          <a
                            href={`/work/${row.id}`}
                            draggable={false}
                            aria-label={`GF-${row.id} ${row.title}: ${plainDay(days.start)} to ${plainDay(days.target)}.${story}`}
                            title={`${row.title}: ${plainDay(days.start)} to ${plainDay(days.target)}.${story}`}
                            onClick={(event) => openForm(event, row)}
                            onPointerDown={(event) => dragStart(event, row)}
                            onPointerMove={(event) => dragMove(event, row)}
                            onPointerUp={() => dragEnd(row)}
                            onPointerCancel={() => { drag.current = null; setMoved(null); }}
                            style={{
                              position: "absolute",
                              top: "50%",
                              marginTop: -BAR / 2,
                              left: x(days.start),
                              width: x(days.target) + data.day - x(days.start),
                              height: BAR,
                              boxSizing: "border-box",
                              overflow: "clip",
                              whiteSpace: "nowrap",
                              lineHeight: `${BAR - 2}px`,
                              border: "1px solid",
                              borderRadius: token("radius.small"),
                              color: token("color.text"),
                              textDecoration: "none",
                              userSelect: "none",
                              cursor: data.can_plan ? "grab" : "pointer",
                              ...colors,
                            }}
                          >
                            <span style={{ ...inView, padding: `0 ${token("space.100")}`, font: token("font.body.small") }}>{row.title}</span>
                            {data.can_plan && <span data-edge="start" style={{ position: "absolute", top: 0, bottom: 0, left: 0, width: 8, cursor: "ew-resize" }} />}
                            {data.can_plan && <span data-edge="end" style={{ position: "absolute", top: 0, bottom: 0, right: 0, width: 8, cursor: "ew-resize" }} />}
                          </a>
                          {row.actual_start && (
                            <div
                              data-part="actual"
                              style={{ position: "absolute", top: "50%", marginTop: BAR / 2 - 5, left: x(row.actual_start), width: Math.max(actualEnd - x(row.actual_start), 3), height: 5, borderRadius: token("radius.small"), background: token("color.background.neutral.bold"), pointerEvents: "none" }}
                            />
                          )}
                        </div>
                      ) : (
                        <div
                          onClick={data.can_plan ? (event) => place(event, row) : undefined}
                          style={{ position: "relative", flex: "none", width: data.width, display: "flex", alignItems: "center", cursor: data.can_plan ? "copy" : undefined }}
                        >
                          <span style={inView}>
                            <Text size="small" color="color.text.subtlest">{data.can_plan ? "No dates · click a day" : "No dates"}</Text>
                          </span>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            );
          })}

          {data.groups.length === 0 && (
            <div style={{ position: "sticky", left: 0, width: "max-content", maxWidth: "100vw", boxSizing: "border-box", padding: token("space.300") }}>
              {data.q ? (
                <Inline space="space.150" alignBlock="center" shouldWrap>
                  <Text>Nothing has “{data.q}” in its name.</Text>
                  <Button onClick={() => { setSearch(""); show({ q: "" }); }}>Show all</Button>
                </Inline>
              ) : (
                <Text>{data.board === "gemba" ? "No process improvements yet." : "No requests yet."}</Text>
              )}
            </div>
          )}
        </div>
      </div>

      {editing && editingRow && (
        <form
          onSubmit={sendForm}
          aria-label={`Dates for GF-${editingRow.id}`}
          style={{
            position: "absolute",
            zIndex: 4,
            right: token("space.200"),
            bottom: token("space.200"),
            width: `min(360px, calc(100% - 2 * ${token("space.200")}))`,
            boxSizing: "border-box",
            padding: token("space.200"),
            background: token("elevation.surface.overlay"),
            boxShadow: token("elevation.shadow.overlay"),
            borderRadius: token("radius.large"),
          }}
        >
          <Stack space="space.150">
            <Heading size="xsmall" as="h2">GF-{editingRow.id} · {editingRow.title}</Heading>
            <Inline space="space.150">
              <label>
                <Text size="small" weight="medium">Start</Text>
                <Textfield type="date" isRequired autoFocus value={editing.start} onChange={(event) => setEditing({ ...editing, start: event.currentTarget.value })} />
              </label>
              <label>
                <Text size="small" weight="medium">Target</Text>
                <Textfield type="date" isRequired min={editing.start} value={editing.target} onChange={(event) => setEditing({ ...editing, target: event.currentTarget.value })} />
              </label>
            </Inline>
            <Inline space="space.100" shouldWrap>
              <Button type="submit" appearance="primary">Set dates</Button>
              {editingRow.start && <Button onClick={() => save(editingRow, null)}>Remove dates</Button>}
              <Button appearance="subtle" onClick={() => setEditing(null)}>Close</Button>
            </Inline>
          </Stack>
        </form>
      )}
    </div>
  );
}
