// The page "Factory flow" of Measures: is the factory moving, and is anything stuck?
// GET /api/measures/flow gives the data (measures_routes.py, api_flow, and factory_measures.py). The first part of this file has
// the parts that the page "Quality" (Quality.tsx) uses too.
import { useEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import Button from "@atlaskit/button/new";
import Heading from "@atlaskit/heading";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import RunChart from "./RunChart";
import Bars from "./Bars";
import { Numbers } from "./MeasureParts";
import { Sessions, sessionLine } from "./Sessions";
import { Table } from "./Table";

type Tone = "good" | "bad" | "neutral";
const toneIcon = { good: token("color.icon.success"), bad: token("color.icon.danger"), neutral: token("color.icon.subtle") };
const toneText = { good: "color.text.success", bad: "color.text.danger", neutral: "color.text.subtle" } as const;
const frame: CSSProperties = { border: `1px solid ${token("color.border")}`, borderRadius: token("radius.large"), padding: token("space.200") };
// Two cards side by side on a wide window, one card for each row on a phone.
export const columns: CSSProperties = { display: "grid", gap: token("space.200"), gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 440px), 1fr))" };

export const field: CSSProperties = {
  font: token("font.body"),
  color: token("color.text"),
  background: token("color.background.input"),
  border: `1px solid ${token("color.border.input")}`,
  borderRadius: token("radius.small"),
  padding: token("space.075"),
  display: "block",
  width: "100%",
  boxSizing: "border-box",
};

// Shows another selection without a page load: the address changes, and the page gets its data again.
export function show(query: Record<string, string>) {
  history.replaceState(null, "", `/measures?${new URLSearchParams(query)}`);
  dispatchEvent(new Event("refresh"));
}

// The answer of the page in one sentence. The dot has the colour of the state, and the sentence names the state.
export function Status(props: { tone: Tone; children: string }) {
  return (
    <Inline space="space.150" alignBlock="start">
      <span aria-hidden style={{ flex: "none", width: 12, height: 12, marginTop: 8, borderRadius: "50%", background: toneIcon[props.tone] }} />
      <Heading size="medium" as="div">{props.children}</Heading>
    </Inline>
  );
}

// The large numbers at the top of a page.
export function Tiles(props: { tiles: { label: string; value: string; note: string; tone: Tone }[] }) {
  return (
    <div style={{ display: "grid", gap: token("space.200"), gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))" }}>
      {props.tiles.map((tile) => (
        <div key={tile.label} style={frame}>
          <Stack space="space.050">
            <Text size="small" color="color.text.subtle">{tile.label}</Text>
            <span style={{ font: token("font.heading.xlarge") }}>{tile.value}</span>
            <Text size="small" color={toneText[tile.tone]}>{tile.note}</Text>
          </Stack>
        </div>
      ))}
    </div>
  );
}

export function Card(props: { id?: string; title: string; line?: ReactNode; children: ReactNode }) {
  return (
    // minWidth: a wide table moves sideways in the card and does not widen the page.
    <section id={props.id} style={{ ...frame, minWidth: 0 }}>
      <Stack space="space.200">
        <Stack space="space.050">
          <Heading size="small" as="h2">{props.title}</Heading>
          {props.line && <Text size="small" color="color.text.subtle">{props.line}</Text>}
        </Stack>
        {props.children}
      </Stack>
    </section>
  );
}

// A part of the page behind a click. It is open when the address names it or a place in it.
export function More(props: { id?: string; title: string; line?: string | null; children: ReactNode }) {
  const box = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const place = location.hash.slice(1);
    if (place && (place === props.id || box.current!.querySelector(`[id="${CSS.escape(place)}"]`))) {
      box.current!.open = true;
      box.current!.scrollIntoView();
    }
  }, []);
  return (
    <details ref={box} id={props.id} style={{ ...frame, minWidth: 0 }}>
      <summary style={{ cursor: "pointer", font: token("font.heading.xsmall") }}>{props.title}</summary>
      <div style={{ paddingTop: token("space.150") }}>
        <Stack space="space.200">
          {props.line && <Text size="small" color="color.text.subtle">{props.line}</Text>}
          {props.children}
        </Stack>
      </div>
    </details>
  );
}

// A list that shows its first rows. A button shows the rest.
export function FirstRows(props: { rows: ReactNode[]; first?: number }) {
  const [all, setAll] = useState(false);
  const rows = all ? props.rows : props.rows.slice(0, props.first ?? 10);
  return (
    <Stack space="space.150">
      {rows}
      {rows.length < props.rows.length && <div><Button onClick={() => setAll(true)}>Show all {props.rows.length}</Button></div>}
    </Stack>
  );
}

// One card for each control chart. The line under a chart tells since when its normal range holds.
// `changeName` names a "change" point; "Normal range changed" without it.
export function ControlCharts(props: { charts: api.TitledChart[]; changeName?: string }) {
  return (
    <div style={columns}>
      {props.charts.map((chart) => (
        <Card key={chart.title} title={chart.title}>
          <RunChart
            title={chart.title}
            unit={chart.unit}
            points={chart.points}
            ranges={chart.ranges}
            noteName="Note"
            changeName={props.changeName ?? "Normal range changed"}
          />
          {chart.since && <Text size="small" color="color.text.subtle">{chart.since}</Text>}
        </Card>
      ))}
    </div>
  );
}

// A select with its name above it. Each option is its value and the text that the reader sees.
export function Choose(props: { label: string; value: string; options: [string, string][]; onChange: (value: string) => void }) {
  return (
    <label>
      <Text size="small" color="color.text.subtle">{props.label}</Text>
      <select style={field} value={props.value} onChange={(event) => props.onChange(event.target.value)}>
        {props.options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
      </select>
    </label>
  );
}

// A time stays on one line in a table cell. A wide table moves sideways in its card.
const oneLine = (time: string) => time.replaceAll(" ", " ");

// A wait in the form that the Factory floor uses: "3 h 12 min".
function duration(minutes: number) {
  const whole = Math.round(minutes);
  return whole < 60 ? `${whole} min` : `${Math.floor(whole / 60)} h ${whole % 60} min`;
}

// The checks of the factory, each a green or red dot, a plain sentence and a link to the place to look.
function Health(props: { lines: api.HealthLine[] }) {
  return (
    <Stack space="space.100">
      {props.lines.map((line) => (
        <Inline key={line.text} space="space.100" alignBlock="start">
          <span aria-hidden style={{ flex: "none", width: 10, height: 10, marginTop: 6, borderRadius: "50%", background: line.ok ? toneIcon.good : toneIcon.bad }} />
          <Text>{line.href ? <a href={line.href}>{line.text}</a> : line.text}</Text>
        </Inline>
      ))}
    </Stack>
  );
}

export default function Measures({ data }: { data: api.Flow }) {
  return (
    <Stack space="space.300">
      <Status tone={data.health_tone}>{data.health_status}</Status>
      <Health lines={data.health} />
      <Card title="Daily summary from the Factory QA Agent" line={data.qa_summary && `Written on ${data.qa_summary.day}`}>
        <Text>
          <span style={{ whiteSpace: "pre-wrap" }}>
            {data.qa_summary?.text ?? "The Factory QA Agent writes its summary of the day here each morning."}
          </span>
        </Text>
      </Card>
      <Numbers numbers={data.numbers} />
      {data.control.length > 0 && <ControlCharts charts={data.control} />}

      <div style={columns}>
        <Card title="Work in and out" line={data.in_out.line}>
          <Table head={data.in_out.head} rows={data.in_out.rows} />
        </Card>
        <Card title={data.stages.title} line="The mean time of the items delivered in the last 30 days">
          <Bars chart={data.stages} />
        </Card>
      </div>

      <div style={columns}>
        <Card title="Work waiting to start" line="The longest wait first">
          {data.queue.length > 0 ? (
            <Table
              head={["Work", "Waiting"]}
              rows={data.queue.map((work) => [
                <Stack space="space.050">
                  <a href={`/work/${work.id}`}>{work.title}</a>
                  {work.state !== "Ready" && <Text size="small" color="color.text.subtle">{work.state}</Text>}
                </Stack>,
                work.age === null ? "Unknown" : oneLine(duration(work.age)),
              ])}
              rowsPerPage={10}
            />
          ) : (
            <Text>Nothing waits. New work is in <a href="/?view=triage">New requests</a> first.</Text>
          )}
        </Card>

        <Card title="What the agents are doing" line={sessionLine(data.sessions)}>
          <Sessions sessions={data.sessions} />
        </Card>
      </div>

    </Stack>
  );
}
