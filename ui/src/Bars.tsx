// Plain bars for a comparison. Each bar has its name and its value in words, so the colour is not the only sign.
import { useState } from "react";
import Button from "@atlaskit/button/new";
import { Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";

const colours = { plain: token("color.chart.brand"), warning: token("color.chart.warning.bold"), danger: token("color.chart.danger.bold") };
const few = 10; // the bars that the reader sees before "Show all"

export default function Bars({ chart }: { chart: api.BarChart }) {
  const [all, setAll] = useState(false);
  if (chart.bars.length === 0) return <Text color="color.text.subtle">{chart.empty}</Text>;
  const full = chart.full ?? Math.max(...chart.bars.map((bar) => bar.value));
  return (
    <Stack space="space.150">
      {(all ? chart.bars : chart.bars.slice(0, few)).map((bar, position) => (
        <div key={position}>
          <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", columnGap: token("space.150") }}>
            <Text weight="medium">{bar.href ? <a href={bar.href}>{bar.name}</a> : bar.name}</Text>
            <Text size="small" color="color.text.subtle">{bar.text}</Text>
          </div>
          <div style={{ height: 8, marginTop: token("space.050"), borderRadius: 4, background: token("color.background.neutral") }}>
            <div
              style={{
                width: `${full > 0 ? Math.min(100, (bar.value / full) * 100) : 0}%`,
                minWidth: bar.value > 0 ? 4 : 0, // a small value stays visible
                height: "100%",
                borderRadius: 4,
                background: colours[bar.tone],
              }}
            />
          </div>
        </div>
      ))}
      {chart.bars.length > few && !all && (
        <div>
          <Button onClick={() => setAll(true)}>Show all {chart.bars.length}</Button>
        </div>
      )}
    </Stack>
  );
}
