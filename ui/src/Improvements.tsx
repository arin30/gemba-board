// The Improvements page (/improvements). GET /api/improvements gives the data (roadmap_routes.py, api_improvements).
// Each improvement is a work item that an agent proposed. Each one names the one measure that it must make lower.
// After its change is delivered, the page shows its result and the charts of its measure before and after the change.
import Lozenge from "@atlaskit/lozenge";
import { Stack, Text } from "@atlaskit/primitives/compiled";
import type * as api from "./api";
import { Section, State } from "./Floor";
import { ControlCharts } from "./Measures";
import { AgentWork } from "./Sessions";
import { Table, WorkLink } from "./Table";

export default function Improvements({ data }: { data: api.Improvements }) {
  return (
    <Stack space="space.400">
      <Text color="color.text.subtle">
        The changes that the agents proposed to how the factory works, and whether each change made its measure lower.
      </Text>

      {data.waiting.length > 0 && (
        <Section title={`Proposals that wait for you · ${data.waiting.length}`}>
          <Stack space="space.100">
            {data.waiting.map((proposal) => (
              <Text key={proposal.id}>
                <WorkLink id={proposal.id} /> {proposal.title}
              </Text>
            ))}
            <a href="/?view=actions">Approve or decline them in My actions</a>
          </Stack>
        </Section>
      )}

      <Section title="Improvements">
        {data.rows.length === 0 ? (
          <Text>No improvement yet. An improvement shows here when an agent proposes one.</Text>
        ) : (
          <Stack space="space.100">
            <Table
              head={["Item", "Improvement", "Measure", "State", "Result"]}
              rows={data.rows.map((row) => [
                <WorkLink id={row.id} />, row.title, row.measure, <State state={row.state} />, <Result result={row.result} />,
              ])}
            />
            <Text size="small" color="color.text.subtle">
              The result compares the 20 items after the change with the normal range before it. Lead time must not get worse.
            </Text>
          </Stack>
        )}
      </Section>

      {data.rows.filter((row) => row.charts.length > 0).map((row) => (
        <Section key={row.id} title={`GF-${row.id} ${row.title} · ${row.result}`}>
          <ControlCharts charts={row.charts} changeName="Change delivered" />
        </Section>
      ))}

      <AgentWork sessions={data.sessions} />
    </Stack>
  );
}

function Result({ result }: { result: string }) {
  const appearance = result === "Better" ? "success" : result === "Worse" ? "removed" : "default";
  return <Lozenge appearance={appearance}>{result}</Lozenge>;
}
