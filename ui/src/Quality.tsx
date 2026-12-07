// The page "Quality" of Measures: is what the factory ships good?
// GET /api/measures/quality gives the data (measures_routes.py, api_quality, quality_page.py and factory_measures.py).
import type { ReactNode } from "react";
import Button from "@atlaskit/button/new";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import Bars from "./Bars";
import { Section } from "./Floor";
import { Numbers } from "./MeasureParts";
import { Card, Choose, columns, ControlCharts, field, FirstRows, More, show, Status, Tiles } from "./Measures";
import { shown } from "./RunChart";
import { Table } from "./Table";

// Shows another selection of this page.
function select(changes: Record<string, string>) {
  show({ ...Object.fromEntries(new URLSearchParams(location.search)), area: "QA", ...changes });
}

// A comparison as plain bars. The longest bar is the largest value. A name can be a button, for example a folder.
function ShareBars(props: { rows: api.ShareBar[]; first?: number; name?: (row: api.ShareBar) => ReactNode }) {
  const largest = Math.max(...props.rows.map((row) => row.value ?? 0), 1);
  return (
    <FirstRows
      first={props.first}
      rows={props.rows.map((row) => (
        <Stack key={row.name} space="space.050">
          <Inline spread="space-between" space="space.100">
            <span style={{ overflowWrap: "anywhere" }}>{props.name?.(row) ?? row.name}</span>
            <Text weight="medium">
              {row.value === null ? "Unknown" : shown(row.value)}
              {row.share !== null && ` · ${Math.round(100 * row.share)}%`}
            </Text>
          </Inline>
          <div style={{ height: 8, borderRadius: 4, background: token("color.background.neutral") }}>
            <div style={{ height: 8, borderRadius: 4, width: `${(100 * (row.value ?? 0)) / largest}%`, background: token("color.chart.brand") }} />
          </div>
        </Stack>
      ))}
    />
  );
}

function Files({ files }: { files: api.FileRanking }) {
  const upper = files.folder.split("/").slice(0, -1).join("/"); // the folder that contains this folder
  return (
    <More id="complexity" title="Complexity of each folder and file" line={files.line}>
      <div style={{ display: "grid", gap: token("space.150"), gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))" }}>
        <Choose
          label="Measure"
          value={files.metric}
          options={[["cognitive", "Effort to read"], ["cyclomatic", "Paths to test"]]}
          onChange={(metric) => select({ metric })}
        />
        <label>
          <Text size="small" color="color.text.subtle">Find in this folder</Text>
          <input type="search" defaultValue={files.search} style={field} onChange={(event) => select({ q: event.target.value })} />
        </label>
      </div>
      {files.folder && (
        <div><Button onClick={() => select({ folder: upper })}>Back to {upper || "all folders"}</Button></div>
      )}
      {files.rows.length > 0 ? (
        <ShareBars
          rows={files.rows}
          name={(row) =>
            row.name.endsWith("/") ? <Button appearance="subtle" spacing="compact" onClick={() => select({ folder: row.name.slice(0, -1) })}>{row.name}</Button> : row.name
          }
        />
      ) : (
        <Text>No name in this folder has this text.</Text>
      )}
    </More>
  );
}

export default function Quality({ data }: { data: api.Quality }) {
  return (
    <Stack space="space.300">
      <Status tone={data.tone}>{data.status}</Status>
      {data.warnings.length > 0 && (
        <SectionMessage appearance="warning" title="A part of the quality data is not current">
          {data.warnings.map((warning) => <p key={warning}>{warning}</p>)}
        </SectionMessage>
      )}
      <Numbers numbers={data.numbers} />
      {data.tiles.length > 0 && <Tiles tiles={data.tiles} />}
      {data.process.length > 0 && <ControlCharts charts={data.process} />}
      {data.charts.length > 0 && <ControlCharts charts={data.charts} />}

      <div style={columns}>
        <Card title={data.hardest.title} line="The effort to read each file: its cognitive complexity">
          <Bars chart={data.hardest} />
        </Card>
        {data.families.length > 0 && (
          <Card title="Where the new code problems come from" line="The rules of the code scan that the problems of the last 30 days break">
            <ShareBars rows={data.families} first={5} />
          </Card>
        )}
      </div>

      {(data.files || data.records.length > 0) && (
        <Section title="More detail">
          <Stack space="space.150">
            {data.files && <Files files={data.files} />}
            {data.records.map((record) => (
              <More key={record.title} title={record.title} line={record.line}>
                <Table head={record.head} rows={record.rows} rowsPerPage={10} />
              </More>
            ))}
          </Stack>
        </Section>
      )}
    </Stack>
  );
}
