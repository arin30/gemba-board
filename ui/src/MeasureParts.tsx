// The parts that the Measures pages "Usage" and "Quality" can share.
import type { ReactNode } from "react";
import Heading from "@atlaskit/heading";
import { Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import Bars from "./Bars";
import { card } from "./Floor";
import RunChart, { shown } from "./RunChart";
import { Table } from "./Table";

type Tone = api.BigNumber["tone"];
const edgeColours = { good: token("color.border.success"), warning: token("color.border.warning"), bad: token("color.border.danger"), plain: token("color.border.bold") };
const textColours = { good: "color.text.success", warning: "color.text.warning", bad: "color.text.danger", plain: "color.text.subtle" } as const;
const columns = (least: number) => ({ display: "grid", gap: token("space.200"), gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${least}px), 1fr))` });

// The answer of the page in one sentence. The colour of the left edge repeats what the sentence tells.
export function Summary(props: { headline: string; detail: string; tone: Tone }) {
  return (
    <div style={{ ...card, borderLeft: `4px solid ${edgeColours[props.tone]}` }}>
      <Stack space="space.050">
        <Heading size="large" as="div">{props.headline}</Heading>
        {props.detail && <Text color="color.text.subtle">{props.detail}</Text>}
      </Stack>
    </div>
  );
}

// A row of large numbers. Under each number is its change against the time before.
export function Numbers({ numbers }: { numbers: api.BigNumber[] }) {
  return (
    <div style={columns(140)}>
      {numbers.map((number) => (
        <div key={number.label} style={card}>
          <Stack space="space.050">
            <Text color="color.text.subtle">{number.label}</Text>
            <Heading size="xlarge" as="div">{number.value}</Heading>
            {number.change && <Text size="small" color={textColours[number.tone]}>{number.change}</Text>}
          </Stack>
        </div>
      ))}
    </div>
  );
}

function Card(props: { title: string; children: ReactNode }) {
  return (
    // Without the least width of 0, a chart keeps the card wider than a narrow window.
    <div style={{ ...card, minWidth: 0 }}>
      <Stack space="space.150">
        <Heading size="small" as="h3">{props.title}</Heading>
        {props.children}
      </Stack>
    </div>
  );
}

// One card for each value over time. A series with no point tells what will appear. `least` is the least width
// of a card in pixels.
export function Charts({ charts, least = 420 }: { charts: api.Series[]; least?: number }) {
  return (
    <div style={columns(least)}>
      {charts.map((chart) => (
        <Card key={chart.title} title={chart.title}>
          {chart.points.length > 0 ? (
            <RunChart
              title={chart.title}
              unit={chart.unit}
              points={chart.points}
              ranges={[]}
              numbers={<Table head={["When", `Value (${chart.unit})`]} rows={chart.points.map((point) => [point.when, shown(point.value)])} />}
            />
          ) : (
            <Text color="color.text.subtle">{chart.empty}</Text>
          )}
        </Card>
      ))}
    </div>
  );
}

// One card for each comparison.
export function BarCharts({ charts }: { charts: api.BarChart[] }) {
  return (
    <div style={columns(320)}>
      {charts.map((chart) => (
        <Card key={chart.title} title={chart.title}>
          <Bars chart={chart} />
        </Card>
      ))}
    </div>
  );
}
