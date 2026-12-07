// The Alerts page. GET /api/alerts gives the data (factory_routes.py, api_alerts).
// An alert is a fault of the factory itself, for example a tool that the board could not update. It is not a work item.
// The page also shows what the Factory QA Agent does, and whether it took each alert.
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import type * as api from "./api";
import { Table, WorkLink } from "./Table";

function QaNow({ now }: { now: api.QaNow }) {
  return (
    <Stack space="space.050">
      <Inline space="space.100" alignBlock="center">
        <Text weight="bold">Factory QA Agent</Text>
        <Lozenge appearance={now.state === "Working now" ? "inprogress" : now.state === "Not running" ? "removed" : "default"}>
          {now.state}
        </Lozenge>
        {now.since && <Text color="color.text.subtle">Screen changed {now.since}</Text>}
      </Inline>
      <Text>{now.report ? `Latest report: ${now.report}` : "No report yet."}</Text>
    </Stack>
  );
}

function QaAlert({ alert }: { alert: api.Alert }) {
  if (alert.qa_state === null) return null;
  return (
    <Stack space="space.050">
      <Lozenge appearance={alert.qa_state === "Picked up" ? "inprogress" : "default"}>{alert.qa_state}</Lozenge>
      {alert.qa_doing && <Text>{alert.qa_doing}</Text>}
    </Stack>
  );
}

export default function Alerts({ data }: { data: api.Alerts }) {
  return (
    <Stack space="space.300">
      <QaNow now={data.qa_now} />
      {data.alerts.length === 0 ? (
        <Text>No alerts. The factory has no fault that needs you.</Text>
      ) : (
        <Table
          head={["Alert", "State", "Since", "Factory QA Agent", "Notice to your phone"]}
          rows={data.alerts.map((alert) => [
            alert.text,
            alert.closed === null ? <Lozenge appearance="removed">Open</Lozenge> : <Lozenge appearance="success">Closed</Lozenge>,
            alert.closed === null ? alert.opened : `${alert.opened} to ${alert.closed}`,
            <QaAlert alert={alert} />,
            alert.notice,
          ])}
          rowsPerPage={25}
          minWidth="800px"
        />
      )}
      {data.waits.length > 0 && (
        <Stack space="space.100">
          <Text weight="bold">Waits the Factory QA Agent checked</Text>
          <Table
            head={["Item", "Waits for", "Action", "When"]}
            rows={data.waits.map((wait) => [<WorkLink id={wait.work_id} />, wait.wait, wait.action, wait.at])}
            minWidth="800px"
          />
        </Stack>
      )}
    </Stack>
  );
}
