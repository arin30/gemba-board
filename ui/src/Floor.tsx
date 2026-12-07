// The Factory floor page. GET /api/floor gives the data (work_routes.py, api_floor).
// The page answers three questions in this order: what the agents work on now, what waits for the reader, and what
// finished. The departments and the list of open work come after.
import type { ReactNode } from "react";
import Button from "@atlaskit/button/new";
import { DropdownItem, DropdownItemGroup } from "@atlaskit/dropdown-menu";
import { DropdownMenu } from "@atlaskit/dropdown-menu/dropdown-menu";
import Heading from "@atlaskit/heading";
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { stateNames } from "./api";
import { Table, WorkLink } from "./Table";

export const card = { padding: token("space.200"), border: `1px solid ${token("color.border")}`, borderRadius: token("radius.large") };

// One large number of the top row.
function Count(props: { value: number; label: string; href?: string }) {
  return (
    <div style={card}>
      <Stack space="space.050">
        <Heading size="xxlarge" as="div">{props.value}</Heading>
        {props.href ? <a href={props.href}>{props.label}</a> : <Text color="color.text.subtle">{props.label}</Text>}
      </Stack>
    </div>
  );
}

export function Section(props: { title: string; children: ReactNode }) {
  return (
    <Stack space="space.150">
      <Heading size="medium" as="h2">{props.title}</Heading>
      {props.children}
    </Stack>
  );
}

const doingColor = {
  planning: "new", building: "inprogress", reviewing: "moved", merged: "success", "testing on the graphics card": "inprogress",
} as const;

// What an agent does or did with an item: "Building GF-12 Title".
function Doing(props: { doing: string; work_id: number; title: string; children?: ReactNode }) {
  return (
    <Inline space="space.100" alignBlock="center" shouldWrap>
      <Lozenge appearance={doingColor[props.doing as keyof typeof doingColor]}>{props.doing}</Lozenge>
      <WorkLink id={props.work_id} />
      <Text>{props.title}</Text>
      {props.children}
    </Inline>
  );
}

export function Overdue() {
  return <Lozenge appearance="removed">Late</Lozenge>;
}


export function State({ state }: { state: string }) {
  const name = stateNames[state] ?? state;
  return <Lozenge appearance={state === "blocked" ? "removed" : "default"}>{name}</Lozenge>;
}

export function NextStep({ next }: { next: api.NextAction | null }) {
  if (!next) return <>None</>;
  return (
    <>
      {next.body} · {next.owner} · {next.due ? `due ${next.due}` : "no due date"} {next.overdue && <Overdue />}
      {next.resume_when && ` · continues when ${next.resume_when}`}
    </>
  );
}

// The filters are links, so Back, reload and a shared link keep them.
function filterLink(department: string, mine: boolean) {
  const query = new URLSearchParams({ ...(department && { department }), ...(mine && { mine: "1" }) }).toString();
  return query ? `/?${query}` : "/";
}

function Filters({ data }: { data: api.Floor }) {
  return (
    <Inline space="space.200" alignBlock="center" shouldWrap>
      {(data.departments.length > 1 || data.department) && (
        <DropdownMenu trigger={data.department || "All departments"} shouldRenderToParent>
          <DropdownItemGroup>
            <DropdownItem href={filterLink("", data.mine)} isSelected={!data.department}>All departments</DropdownItem>
            {data.departments.map((d) => (
              <DropdownItem key={d} href={filterLink(d, data.mine)} isSelected={d === data.department}>{d}</DropdownItem>
            ))}
          </DropdownItemGroup>
        </DropdownMenu>
      )}
      <a href={filterLink(data.department, !data.mine)}>{data.mine ? "Show everyone's work" : "Show only my work"}</a>
      {(data.department || data.mine) && <a href="/">Show all</a>}
    </Inline>
  );
}

function InWork({ d }: { d: api.FloorDepartment }) {
  return (
    <Inline space="space.100" alignBlock="center" shouldWrap>
      <Text>{d.active} of {d.slots}</Text>
      {d.active > d.slots && <Lozenge appearance="removed">Over the limit</Lozenge>}
      {d.active === d.slots && <Lozenge appearance="moved">Full</Lozenge>}
    </Inline>
  );
}

function Departments({ data }: { data: api.Floor }) {
  if (data.floor.length === 0) {
    return data.department ? (
      <Text>No department has the name {data.department}. <a href="/">Show all</a></Text>
    ) : (
      <Text>No department is set up yet. Set the departments in <a href="/operations#settings-departments">Settings</a>.</Text>
    );
  }
  return (
    <Table
      head={["Department", "In work", "Waiting list"]}
      rows={data.floor.map((d) => [
        d.role,
        <InWork d={d} />,
        d.backlog.length > 0 ? <Inline space="space.100" shouldWrap>{d.backlog.map((id) => <WorkLink key={id} id={id} />)}</Inline> : "None",
      ])}
    />
  );
}

export function AddWork({ capture }: { capture: api.Capture }) {
  return (
    <form method="post" action="/work">
      <input type="hidden" name="csrf" value={capture.csrf} />
      <input type="hidden" name="key" value={capture.key} />
      <Stack space="space.100">
        <Textfield name="title" isRequired maxLength={300} placeholder="What must be done?" aria-label="What must be done?" />
        <Textfield name="detail" maxLength={6000} placeholder="Details (optional)" aria-label="Details" />
        <Inline space="space.150">
          <label>
            <Text size="small" weight="medium">Start day</Text>
            <Textfield name="start" type="date" isRequired />
          </label>
          <label>
            <Text size="small" weight="medium">End day</Text>
            <Textfield name="target" type="date" isRequired />
          </label>
        </Inline>
        <Inline space="space.100" shouldWrap>
          <Button type="submit" name="kind" value="request" appearance="primary">Ask the factory</Button>
          {/* A to-do is not on the roadmap, so it needs no days. */}
          <Button type="submit" name="kind" value="todo" formNoValidate>Add as my to-do</Button>
        </Inline>
      </Stack>
    </form>
  );
}

export default function Floor({ data }: { data: api.Floor }) {
  // A blocked item that waits for the reader is in "Waiting for you" already, so it is not shown a second time.
  const blocked = data.work.filter((w) => w.state === "blocked" && !data.decisions.some((d) => d.work_id === w.id));
  return (
    <Stack space="space.400">
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(96px, 1fr))", gap: token("space.200") }}>
        <Count value={data.working.length} label="Working now" />
        <Count value={data.decisions.length} label="Waiting for you" href="/?view=actions" />
        <Count value={data.finished_day} label="Finished in 24 hours" />
      </div>

      {data.saved && (
        <SectionMessage appearance="success">
          <p>
            Saved <WorkLink id={data.saved.work_id} /> {data.saved.title} <State state={data.saved.state} /> · Next step: {data.saved.next_step}
          </p>
        </SectionMessage>
      )}

      {data.attention.length > 0 && (
        <SectionMessage appearance="warning" title="Needs attention">
          {data.attention.map((a) => <p key={a.text}><Lozenge appearance="moved">{a.mark}</Lozenge> {a.text}</p>)}
        </SectionMessage>
      )}

      <Section title="Working now">
        {data.working.map((w) => (
          <Doing key={w.work_id} {...w}>
            <Text color="color.text.subtle">{w.tool ? `${w.tool} · ` : ""}for {w.working_for}</Text>
          </Doing>
        ))}
        {data.working.length === 0 && (
          <Text>
            No agent works now. The autopilot is {data.autopilot_on ? "on and starts the next item by itself" : "off"}.{" "}
            {!data.autopilot_on && <a href="/operations#autopilot">Turn it on in Settings</a>}
          </Text>
        )}
      </Section>

      {data.decisions.length > 0 && (
        <Section title="Waiting for you">
          {data.decisions.map((d) => (
            <Inline key={d.work_id + d.body} space="space.100" alignBlock="center" shouldWrap>
              <a href={`/work/${d.work_id}`}>{d.body}</a>
              <Text color="color.text.subtle">GF-{d.work_id} {d.title} · {d.due ? `due ${d.due}` : `for ${d.waiting}`}</Text>
              {d.overdue && <Overdue />}
            </Inline>
          ))}
        </Section>
      )}

      {blocked.length > 0 && (
        <Section title="Stopped">
          {blocked.map((w) => (
            <Text key={w.id}>
              <WorkLink id={w.id} /> {w.title} · {w.next ? <NextStep next={w.next} /> : "Nothing blocks it now. It can go back to New requests."}
            </Text>
          ))}
        </Section>
      )}

      <Section title="Finished">
        {data.finished.map((f) => (
          <Doing key={f.at + f.work_id + f.doing} {...f}>
            <Text color="color.text.subtle">{f.url ? <a href={f.url}>{f.note}</a> : f.note} · {f.at}</Text>
          </Doing>
        ))}
        {data.finished.length === 0 && <Text>Nothing finished yet.</Text>}
      </Section>

      <Section title="Next">
        {data.next.map((n) => <Doing key={n.work_id} {...n} />)}
        {data.next.length === 0 && <Text>Nothing waits to start.</Text>}
        {data.deferred > 0 && <Text color="color.text.subtle">{data.deferred} more for a later stage of the plan</Text>}
      </Section>

      {data.stages.length > 0 && (
        <Section title="Plan">
          <Inline space="space.200" shouldWrap>
            {data.stages.map((s, i) => (
              <Inline key={s.name} space="space.100" alignBlock="center">
                <Text weight={s.state === "now" ? "bold" : "regular"}>{i + 1}. {s.name}</Text>
                <Lozenge appearance={({ done: "success", now: "inprogress", later: "default" } as const)[s.state]}>{s.state}</Lozenge>
              </Inline>
            ))}
          </Inline>
          <details>
            <summary>About the plan</summary>
            {data.stages.map((s) => (
              <Text as="p" key={s.name}>
                {s.name}: {s.text} {s.issues.map((href) => <a key={href} href={href}>#{href.split("/").pop()} </a>)}
              </Text>
            ))}
          </details>
        </Section>
      )}

      {data.capture && <Section title="Add work"><AddWork capture={data.capture} /></Section>}

      <Section title={data.mine ? "My work" : "Departments"}>
        <Filters data={data} />
        {!data.mine && <Departments data={data} />}
      </Section>

      <Section title={data.mine ? "My open work" : "All open work"}>
        {data.work.length > 0 ? (
          <Table
            rowsPerPage={10}
            head={["Work", "Kind", "State", "Owner", "Last change", "Next step"]}
            rows={data.work.map((w) => [
              <>
                <WorkLink id={w.id} /> <a href={`/work/${w.id}`}>{w.title}</a>
                {w.upstream && <> · <a href={w.upstream_href!}>{w.upstream}</a></>}
              </>,
              w.kind === "todo" ? "To-do" : "Request",
              <State state={w.state} />,
              w.owner ?? "Nobody yet",
              w.changed,
              <NextStep next={w.next} />,
            ])}
          />
        ) : (
          <Text>{data.mine ? "No open work is yours." : "No open work."} {(data.mine || data.department) && <a href="/">Show all</a>}</Text>
        )}
      </Section>
    </Stack>
  );
}
