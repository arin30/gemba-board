// A run chart: values in time order joined by a line, with the usual level of each part of the chart. The board
// sends the numbers and this component draws them as SVG (decision record 0001: no chart library).
import { useEffect, useRef, useState } from "react";
import type { PointerEvent, ReactNode } from "react";
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { Table } from "./Table";

const height = 220;
const edge = { left: 44, right: 12, top: 12, bottom: 24 };
const quiet = { fill: token("color.text.subtle"), font: token("font.body.small") };
const markNames = { unusual: "Unusual point", change: "Speed changed" };

export function shown(value: number) {
  return value.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

// Round values for the axis: steps of 1, 2 or 5 times a power of ten, about four steps from low to high.
function axisValues(low: number, high: number) {
  const rough = (high - low || 1) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((times) => times * power).find((size) => size >= rough)!;
  const first = Math.floor(low / step);
  const last = Math.max(Math.ceil(high / step), first + 1);
  return Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step);
}

// The plain word for the direction: the mean of the newer half of the values against the mean of the older half.
function trend(values: number[]) {
  if (values.length < 4) return null;
  const half = Math.floor(values.length / 2);
  const mean = (part: number[]) => part.reduce((sum, value) => sum + value, 0) / part.length;
  const older = mean(values.slice(0, half));
  const newer = mean(values.slice(-half));
  if (Math.abs(newer - older) <= 0.1 * Math.abs(older)) return "Steady";
  return newer > older ? "Rising" : "Falling";
}

// One point. An unusual point differs in shape and in colour. A point where the speed changed is hollow.
function Mark(props: { mark: api.ChartPoint["mark"]; x: number; y: number }) {
  const { x, y } = props;
  const ring = { stroke: token("elevation.surface"), strokeWidth: 2 };
  if (props.mark === "unusual") {
    return <path d={`M ${x},${y - 7} L ${x + 7},${y} L ${x},${y + 7} L ${x - 7},${y} Z`} style={{ fill: token("color.chart.danger"), ...ring }} />;
  }
  if (props.mark === "change") {
    return <circle cx={x} cy={y} r={4.5} style={{ fill: token("elevation.surface"), stroke: token("color.chart.brand"), strokeWidth: 2 }} />;
  }
  return <circle cx={x} cy={y} r={4} style={{ fill: token("color.chart.brand"), ...ring }} />;
}

export default function RunChart(props: {
  title: string;
  unit: string;
  points: api.ChartPoint[]; // one or more, the oldest first
  ranges: api.ChartRange[];
  numbers?: ReactNode; // the tables behind "Show the numbers"; without it, a table of the points
  noteName?: string; // the name of the column of the notes in that table; "Work" without it
  changeName?: string; // the name of a "change" point; "Speed changed" without it
}) {
  const { points, ranges, unit } = props;
  const names = { ...markNames, change: props.changeName ?? markNames.change };
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [active, setActive] = useState<number | null>(null); // the position of the point under the pointer or in focus
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);

  const newest = points[points.length - 1];
  const unusual = points.filter((point) => point.mark === "unusual").length;
  const reviewed = ranges.filter((range) => range.centre !== null && range.upper !== null);
  const newestRange = reviewed.find((range) => range.last === points.length - 1);
  const word = trend(points.map((point) => point.value));
  // Without a usual level and without an unusual point, the chart has no state to show.
  const status = unusual > 0 ? `${unusual} unusual ${unusual === 1 ? "point" : "points"}` : reviewed.length > 0 ? "At the usual level" : "";
  const noted = points.some((point) => point.note);

  const values = [...points.map((point) => point.value), ...reviewed.flatMap((range) => [range.lower ?? range.centre!, range.upper!])];
  const axis = axisValues(Math.min(...values), Math.max(...values));
  const low = axis[0];
  const high = axis[axis.length - 1];
  const right = width - edge.right;
  const step = (right - edge.left) / Math.max(points.length - 1, 1);
  const x = (position: number) => edge.left + position * step;
  const y = (value: number) => edge.top + ((high - value) / (high - low)) * (height - edge.top - edge.bottom);
  const firstDay = points[0].when.split(",")[0];
  const lastDay = newest.when.split(",")[0];
  // The data can get shorter between two loads, so the active position can be past the end.
  const hover = active === null ? undefined : points[active];

  function pointTo(event: PointerEvent<SVGSVGElement>) {
    const position = Math.round((event.clientX - event.currentTarget.getBoundingClientRect().left - edge.left) / step);
    setActive(Math.max(0, Math.min(points.length - 1, position)));
  }

  return (
    <Stack space="space.150">
      <Stack space="space.050">
        <Inline space="space.150" alignBlock="end" shouldWrap>
          <span style={{ font: token("font.heading.xxlarge") }}>{shown(newest.value)}</span>
          <Text color="color.text.subtle">{word ? `${unit} · ${word}` : unit}</Text>
          {status && <Lozenge appearance={unusual > 0 ? "removed" : "success"}>{status}</Lozenge>}
        </Inline>
        {newestRange && (
          <Text size="small" color="color.text.subtle">
            Usual level {newestRange.lower === null ? "up to" : `${shown(newestRange.lower)} to`} {shown(newestRange.upper!)} {unit}
          </Text>
        )}
      </Stack>

      {/* The height is fixed, so the page does not move when the chart appears. */}
      <div ref={box} style={{ position: "relative", height }}>
        {width > 0 && (
          <svg
            width={width}
            height={height}
            style={{ display: "block", touchAction: "pan-y" }}
            onPointerMove={pointTo}
            onPointerDown={pointTo}
            onPointerLeave={() => setActive(null)}
          >
            <g role="img" aria-label={`${props.title}. Newest value ${shown(newest.value)} ${unit}. ${unusual > 0 ? status : "No unusual point"}.`}>
              {axis.map((value) => (
                <g key={value}>
                  <line x1={edge.left} x2={right} y1={y(value)} y2={y(value)} style={{ stroke: token("color.border") }} />
                  <text x={edge.left - 8} y={y(value) + 4} textAnchor="end" style={quiet}>{shown(value)}</text>
                </g>
              ))}
              <text x={edge.left} y={height - 4} style={quiet}>{firstDay}</text>
              {lastDay !== firstDay && <text x={right} y={height - 4} textAnchor="end" style={quiet}>{lastDay}</text>}
              {ranges.map((range) => {
                const start = Math.max(edge.left, x(range.first) - step / 2);
                const end = Math.min(right, x(range.last) + step / 2);
                const line = { stroke: token("color.text.subtlest"), strokeWidth: 1 };
                return (
                  <g key={range.first}>
                    {range.centre !== null && range.upper !== null && (
                      <>
                        <rect
                          x={start}
                          y={y(range.upper)}
                          width={end - start}
                          height={y(range.lower ?? low) - y(range.upper)}
                          style={{ fill: token("color.chart.brand"), fillOpacity: 0.1 }}
                        />
                        <line x1={start} x2={end} y1={y(range.centre)} y2={y(range.centre)} style={line} />
                        {[range.lower, range.upper].map(
                          (limit) => limit !== null && <line key={limit} x1={start} x2={end} y1={y(limit)} y2={y(limit)} style={{ ...line, strokeDasharray: "4 4" }} />,
                        )}
                      </>
                    )}
                  </g>
                );
              })}
              <polyline
                points={points.map((point, position) => `${x(position)},${y(point.value)}`).join(" ")}
                style={{ fill: "none", stroke: token("color.chart.brand"), strokeWidth: 2, strokeLinejoin: "round", strokeLinecap: "round" }}
              />
              {hover && <line x1={x(active!)} x2={x(active!)} y1={edge.top} y2={height - edge.bottom} style={{ stroke: token("color.border.bold") }} />}
            </g>
            {points.map((point, position) => {
              const name = [`${point.when}: ${shown(point.value)} ${unit}`, point.note, names[point.mark as keyof typeof names]].filter(Boolean).join(", ");
              const focus = { "aria-label": name, onFocus: () => setActive(position), onBlur: () => setActive(null) };
              const drawing = (
                <>
                  {/* The area that takes the pointer is larger than the mark. */}
                  <circle cx={x(position)} cy={y(point.value)} r={12} style={{ fill: "none", pointerEvents: "all" }} />
                  <Mark mark={point.mark} x={x(position)} y={y(point.value)} />
                </>
              );
              return point.href ? (
                <a key={position} href={point.href} {...focus}>{drawing}</a>
              ) : (
                <g key={position} tabIndex={0} role="img" {...focus}>{drawing}</g>
              );
            })}
          </svg>
        )}
        {hover && (
          <div
            style={{
              position: "absolute",
              left: Math.max(100, Math.min(width - 100, x(active!))),
              top: y(hover.value) - 12,
              transform: "translate(-50%, -100%)",
              pointerEvents: "none",
              whiteSpace: "nowrap",
              padding: `${token("space.050")} ${token("space.100")}`,
              borderRadius: token("radius.small"),
              background: token("color.background.neutral.bold"),
              color: token("color.text.inverse"),
              font: token("font.body.small"),
            }}
          >
            <strong>{shown(hover.value)} {unit}</strong>
            <div>{hover.when}</div>
            <div>{[hover.note, names[hover.mark as keyof typeof names]].filter(Boolean).join(" · ")}</div>
          </div>
        )}
      </div>

      {points.some((point) => point.mark !== "usual") && (
        <Inline space="space.200" shouldWrap>
          {(["unusual", "change"] as const)
            .filter((mark) => points.some((point) => point.mark === mark))
            .map((mark) => (
              <Inline key={mark} space="space.050" alignBlock="center">
                <svg width={16} height={16} aria-hidden><Mark mark={mark} x={8} y={8} /></svg>
                <Text size="small" color="color.text.subtle">{names[mark]}</Text>
              </Inline>
            ))}
        </Inline>
      )}

      <details>
        <summary>Show the numbers</summary>
        {props.numbers ?? (
          <Table
            head={["When", unit ? `Value (${unit})` : "Value", ...(noted ? [props.noteName ?? "Work"] : []), "Mark"]}
            rows={points.map((point) => [
              point.when,
              shown(point.value),
              ...(noted ? [point.note] : []),
              point.mark === "usual" ? "" : point.href ? <a href={point.href}>{names[point.mark]}</a> : names[point.mark],
            ])}
            rowsPerPage={10}
          />
        )}
      </details>
    </Stack>
  );
}
