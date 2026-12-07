// The open agent runs, for each page that lists them: Factory flow and Improvements. The board gives the same
// rows to each page (work_view.py, agent_sessions).
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { WorkLink } from "./Table";

// "2 open agent runs · 1 stuck"
export function sessionLine(sessions: api.AgentSession[]) {
  const stuck = sessions.filter((session) => session.report_status === "blocked").length;
  return `${sessions.length} open agent ${sessions.length === 1 ? "run" : "runs"}${stuck > 0 ? ` · ${stuck} stuck` : ""}`;
}

export function Sessions({ sessions }: { sessions: api.AgentSession[] }) {
  if (sessions.length === 0) return <Text>No agent works now.</Text>;
  return (
    <Stack space="space.150">
      {sessions.map((run) => (
        <Stack key={`${run.work_id} ${run.step}`} space="space.050">
          <Inline space="space.100" alignBlock="center" shouldWrap>
            <WorkLink id={run.work_id} />
            <Text>{run.step}</Text>
            {run.report_status === "blocked" ? <Lozenge appearance="removed">Stuck</Lozenge> : <Lozenge>{run.state}</Lozenge>}
            {run.merged.map((address) => <a key={address} href={address}>Merged: PR {address.split("/").pop()}</a>)}
          </Inline>
          {run.report && <Text size="small" color="color.text.subtle">{run.report}</Text>}
        </Stack>
      ))}
    </Stack>
  );
}

// The agent runs in a fold, for a page whose subject is not the agents. The fold stays closed until the reader opens it.
export function AgentWork({ sessions }: { sessions: api.AgentSession[] }) {
  return (
    <details>
      <summary>What the agents are doing · {sessionLine(sessions)}</summary>
      <div style={{ paddingTop: token("space.100") }}>
        <Sessions sessions={sessions} />
      </div>
    </details>
  );
}
