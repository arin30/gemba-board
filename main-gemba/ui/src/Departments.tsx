// The Departments page. GET /api/departments gives the data (web.py, api_departments).
// The page answers one question: which team is busy, which team is short, and how many agents does each have?
import { useState } from "react";
import IconButton from "@atlaskit/button/icon/button";
import Heading from "@atlaskit/heading";
import AddIcon from "@atlaskit/icon/core/add";
import MinusIcon from "@atlaskit/icon/core/minus";
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { card } from "./Floor";
import { Table, WorkLink } from "./Table";

const names: Record<string, string> = { planning: "Planning", engineering: "Engineering", qa: "Quality checks" };

const periodNames: Record<number, string> = { 300: "5 hours", 10080: "7 days" };

const agents = (count: number) => `${count} agent${count === 1 ? "" : "s"}`;
const items = (count: number) => `${count} item${count === 1 ? " waits" : "s wait"}`;

function usageStatus(reading: api.UsageReading, usage: api.Usage) {
  if (reading.limited) return "At the limit";
  if (reading.warning) return `Above the ${usage.warning} % warning`;
  return reading.current ? "OK" : "Reset since this reading";
}

// Sends the new size of a department to the board. Gives the reason when the board refuses it.
async function saveSize(data: api.Departments, role: string, size: number) {
  try {
    const response = await fetch("/operations/department", {
      method: "POST",
      headers: { Accept: "application/json" },
      // The board accepts a form with the same key only once, so each size of each department has its own key.
      body: new URLSearchParams({ csrf: data.csrf, key: `${data.key}-${role}-${size}`, role, slots: String(size) }),
    });
    if (response.ok) {
      dispatchEvent(new Event("refresh")); // main.tsx gets the data again at once
      return "";
    }
    return String((await response.json()).detail);
  } catch {
    return "The board did not answer. Load the page again.";
  }
}

function Count(props: { value: number; label: string }) {
  return (
    <Stack space="space.0">
      <Heading size="xlarge" as="div">{props.value}</Heading>
      <Text color="color.text.subtle">{props.label}</Text>
    </Stack>
  );
}

// How much of the department is at work: a full bar means that no agent is free.
function LoadBar(props: { atWork: number; size: number; short: boolean }) {
  const share = props.size > 0 ? Math.min(1, props.atWork / props.size) : 0;
  return (
    <div
      role="img"
      aria-label={`${props.atWork} of ${agents(props.size)} at work`}
      style={{ height: 8, borderRadius: 4, background: token("color.background.neutral"), overflow: "hidden" }}
    >
      <div
        style={{
          width: `${share * 100}%`,
          height: "100%",
          background: token(props.short ? "color.background.danger.bold" : "color.background.brand.bold"),
        }}
      />
    </div>
  );
}

function DepartmentCard(props: { department: api.Department; data: api.Departments; short: boolean; onRefusal: (reason: string) => void }) {
  const { department, data, short } = props;
  const { role, holds, waiting, slots, approved, request } = department;
  // A department with no size of its own can use each place of the factory.
  const size = slots ?? data.total;
  const change = async (next: number) => props.onRefusal(await saveSize(data, role, next));
  return (
    <div style={card}>
      <Stack space="space.150">
        <Inline spread="space-between" alignBlock="center">
          <Heading size="small" as="h2">{names[role]}</Heading>
          {short ? <Lozenge appearance="removed">Short</Lozenge> : holds > 0 ? <Lozenge appearance="inprogress">At work</Lozenge> : <Lozenge>Free</Lozenge>}
        </Inline>
        <Inline space="space.400">
          <Count value={holds} label="At work" />
          <Count value={waiting} label="Waiting" />
        </Inline>
        <LoadBar atWork={holds} size={size} short={short} />
        <Inline spread="space-between" alignBlock="center">
          <Text>
            {slots !== null && approved !== null && approved !== slots ? `${agents(slots)} now · up to ${approved} approved` : agents(size)}
          </Text>
          {data.can_change && (
            <Inline space="space.050">
              <IconButton icon={MinusIcon} label={`One agent less for ${names[role]}`} isDisabled={size <= 1} onClick={() => change(size - 1)} />
              <IconButton icon={AddIcon} label={`One agent more for ${names[role]}`} isDisabled={size >= data.total} onClick={() => change(size + 1)} />
            </Inline>
          )}
        </Inline>
        {request !== null && <a href={`/work/${request}`}>Waits for your approval: a change of the size</a>}
        {department.note && <Text size="small" color="color.text.subtle">{department.note} {department.noted_at}</Text>}
      </Stack>
    </div>
  );
}

export default function Departments({ data }: { data: api.Departments }) {
  const { departments, usage, tools } = data;
  const [refusal, setRefusal] = useState("");
  const atWork = departments.reduce((sum, d) => sum + d.holds, 0);
  // A department is short when work waits and it has no free agent, or the whole factory has none.
  const short = departments.filter((d) => d.waiting > 0 && (d.holds >= (d.slots ?? data.total) || atWork >= data.total));
  const status = !data.autopilot_on
    ? "The autopilot is off. No agent starts."
    : short.length > 0
      ? short.map((d) => `${names[d.role]} is short: ${items(d.waiting)}.`).join(" ")
      : "All teams keep up.";
  // The board sends who an agent is only to a reader with the "operate" grant.
  const showIdentity = data.agents.some((agent) => agent.identity !== null);
  return (
    <Stack space="space.300">
      <Stack space="space.050">
        <Heading size="large" as="div">{status}</Heading>
        <Text color="color.text.subtle">
          {data.autopilot_on && `Up to ${agents(data.total)} at one time in the factory · `}
          <a href="/operations#autopilot">{data.autopilot_on ? "Change the total" : "Turn the autopilot on"} in Settings</a>
        </Text>
      </Stack>

      {refusal && <SectionMessage appearance="error" title="Not saved"><p>{refusal}</p></SectionMessage>}

      {tools.filter((t) => t.update_failed).map((t) => (
        <SectionMessage key={t.tool} appearance="warning" title={`${t.tool[0].toUpperCase() + t.tool.slice(1)} needs an update by hand`}>
          <p>The board could not update this tool. Update it by hand on the computer where the agents run. The board tries again each day.</p>
        </SectionMessage>
      ))}

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: token("space.200") }}>
        {departments.map((d) => (
          <DepartmentCard key={d.role} department={d} data={data} short={short.includes(d)} onRefusal={setRefusal} />
        ))}
      </div>

      {data.agents.length > 0 && (
        <details>
          <summary>Agents · {data.agents.length}</summary>
          <Table
            head={["Team", ...(showIdentity ? ["Agent"] : []), "State", "Work now"]}
            rows={data.agents.map((a) => [
              names[a.department] ?? a.department,
              ...(showIdentity ? [<>{a.name}<br /><Text size="small" color="color.text.subtle">{a.identity}</Text></>] : []),
              a.state,
              a.work_id === null ? "None" : <WorkLink id={a.work_id} href={a.work_href} />,
            ])}
          />
        </details>
      )}

      {tools.length > 0 && (
        <details>
          <summary>Agent tools that the board found</summary>
          <Table
            head={["Tool", "Version", "Status", "Last update"]}
            rows={tools.map((t) => [t.tool[0].toUpperCase() + t.tool.slice(1), t.version, t.status, t.last_update])}
          />
        </details>
      )}

      {usage && (
        <details>
          <summary>Use of the agent tools</summary>
          <Table
            head={["Tool", "Period", "Used", "Starts again", "Status"]}
            rows={usage.readings.map((r) => [
              r.tool[0].toUpperCase() + r.tool.slice(1),
              periodNames[r.window_minutes] ?? `${r.window_minutes} minutes`,
              `${r.used_percent.toFixed(0)} % · read ${r.read}`,
              r.resets,
              usageStatus(r, usage),
            ])}
          />
        </details>
      )}
    </Stack>
  );
}
