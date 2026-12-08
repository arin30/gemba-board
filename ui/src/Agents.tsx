// The Agents page. GET /api/agents gives the data (factory_routes.py, api_agents; agents_page.py).
// It lists each agent of the board: the work sessions, the background agents and the scheduled jobs.
import Lozenge from "@atlaskit/lozenge";
import { Stack, Text } from "@atlaskit/primitives/compiled";
import type * as api from "./api";
import { Table, WorkLink } from "./Table";

export default function Agents({ data }: { data: api.Agents }) {
  return (
    <Stack space="space.300">
      <Stack space="space.100">
        <Text weight="bold">Background agents</Text>
        <Table
          head={["Agent", "State", "Last activity", "Detail", "Next step"]}
          rows={data.background.map((agent) => [
            agent.name,
            agent.state,
            agent.last_activity ?? "None yet",
            agent.detail ?? "",
            agent.link ? <a href={agent.link}>{agent.link_text}</a> : "",
          ])}
          minWidth="800px"
        />
      </Stack>
      <Stack space="space.100">
        <Text weight="bold">Scheduled jobs</Text>
        <Table
          head={["Job", "Runs every", "Last run", "Result"]}
          rows={data.jobs.map((job) => [
            job.name,
            job.every,
            job.last_run ?? "Not run yet",
            job.result === null ? "" : <Lozenge appearance={job.result === "ok" ? "success" : "removed"}>{job.result}</Lozenge>,
          ])}
          minWidth="800px"
        />
      </Stack>
      <Stack space="space.100">
        <Text weight="bold">Work sessions</Text>
        {data.sessions.length === 0 ? (
          <Text>No session yet. The autopilot starts a session when an item is ready.</Text>
        ) : (
          <Table
            head={["Item", "Stage", "Tool", "Model", "State", "Started", "Last change", "Session"]}
            rows={data.sessions.map((session) => [
              <WorkLink id={session.work_id} />,
              session.stage,
              session.tool,
              session.model,
              <Lozenge appearance={session.open ? "inprogress" : "default"}>{session.state}</Lozenge>,
              session.started,
              session.changed,
              session.name,
            ])}
            rowsPerPage={25}
            minWidth="900px"
          />
        )}
      </Stack>
    </Stack>
  );
}
