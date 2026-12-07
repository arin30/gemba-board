// The views "My actions", "Completed to-dos" and "New requests" of the Work page. GET /api/work gives the data
// (work_routes.py, api_work). My actions is where the reader answers the factory: each request is one card with its answer
// controls. Each form posts to a form route of the board, and the board then sends the reader back to this page.
import type { ReactNode } from "react";
import Button from "@atlaskit/button/new";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import TextArea from "@atlaskit/textarea";
import Textfield from "@atlaskit/textfield";
import type * as api from "./api";
import { AddWork, Overdue, Section, State, card } from "./Floor";
import { Table, WorkLink, WorkName } from "./Table";

// A form of this page. `end` makes its key different from the keys of the other forms.
function Form(props: { data: api.WorkList; action: string; end: string; fields?: Record<string, string | number>; children: ReactNode }) {
  return (
    <form method="post" action={props.action}>
      <input type="hidden" name="csrf" value={props.data.csrf} />
      <input type="hidden" name="key" value={`${props.data.key}-${props.end}`} />
      {/* The board sends the reader back to My actions after a post that names this page. */}
      <input type="hidden" name="from" value="work" />
      {Object.entries(props.fields ?? {}).map(([name, value]) => <input key={name} type="hidden" name={name} value={value} />)}
      {props.children}
    </form>
  );
}

// What the reader does to close one action.
function Answer({ a, data }: { a: api.MyAction; data: api.WorkList }) {
  const action = `/work/${a.work_id}/actions/${a.id}`;
  if (a.do === "decide") {
    return (
      <Form data={data} action={`${action}/proposal`} end={`decide-${a.id}`} fields={{ version: a.version, work_version: a.work_version! }}>
        <Stack space="space.100" alignInline="start">
          <TextArea name="note" maxLength={16000} placeholder="A change that you want, or your reason (optional)" aria-label="A change that you want, or your reason (optional)" />
          <Inline space="space.100">
            <Button type="submit" name="decision" value="approve" appearance="primary">Approve</Button>
            <Button type="submit" name="decision" value="decline">Decline</Button>
          </Inline>
        </Stack>
      </Form>
    );
  }
  if (a.do === "answer") {
    return (
      // The text of the request names the two choices, so the card shows the two buttons.
      <Stack space="space.100" alignInline="start">
        <Form data={data} action={`/work/${a.work_id}/session`} end={`answer-${a.id}`} fields={{ kind: "reply" }}>
          <Stack space="space.100" alignInline="start">
            <TextArea name="body" isRequired maxLength={16000} placeholder="Your reply" aria-label="Your reply" />
            <Button type="submit" appearance="primary">Send reply</Button>
          </Stack>
        </Form>
        <Form data={data} action={`${action}/complete`} end={`done-${a.id}`} fields={{ version: a.version }}>
          <Button type="submit">Mark done</Button>
        </Form>
      </Stack>
    );
  }
  if (a.do === "done" || a.do === "report") {
    return (
      <Form data={data} action={`${action}/complete`} end={`done-${a.id}`} fields={{ version: a.version }}>
        <Inline space="space.100" alignBlock="center" shouldWrap>
          {a.do === "report" && <Textfield name="evidence" width="xlarge" isRequired maxLength={2000} placeholder="What did you do?" aria-label="What did you do?" />}
          <Button type="submit">Mark done</Button>
        </Inline>
      </Form>
    );
  }
  // The item page has the form for this action. The reader cannot close an action that belongs to another person.
  return <a href={`/work/${a.work_id}#action-${a.id}`}>{a.backup_for ? "Open the item" : "Answer on the item page"}</a>;
}

function Request({ a, data }: { a: api.MyAction; data: api.WorkList }) {
  // The first line of a request is what the reader must decide or do; the other lines give the reason and the choices.
  const [first, ...lines] = a.body.split("\n");
  const rest = lines.join("\n");
  return (
    <div style={card}>
      <Stack space="space.150">
        <Inline space="space.100" alignBlock="center" shouldWrap>
          {/* The headline is the work itself. A request can be about one step of the work only, and a reader who
              saw the request as the headline judged the work by it. */}
          <Text weight="bold"><WorkLink id={a.work_id} /> {a.title}</Text>
          {a.overdue && <Overdue />}
        </Inline>
        {/* The title of a to-do is the request itself. */}
        {a.title !== a.body && <Text><Text weight="medium">Your step now:</Text> {first}</Text>}
        {rest && <div style={{ whiteSpace: "pre-line" }}><Text>{rest}</Text></div>}
        <Text color="color.text.subtle">
          {a.due ? `due ${a.due}` : `waits ${a.waiting}`}
          {a.backup_for && ` · for ${a.backup_for}`}
        </Text>
        <Answer a={a} data={data} />
        {(a.resume_when || a.evidence || a.notice) && (
          <details>
            <summary>Details</summary>
            {a.resume_when && <Text as="p">Done when: {a.resume_when}</Text>}
            {a.evidence && <Text as="p">Last note: {a.evidence}</Text>}
            {a.notice && <Text as="p">{a.notice}</Text>}
          </details>
        )}
      </Stack>
    </div>
  );
}

// The receipt of the last save. After a decision on a new request, it has the form that moves the item back.
function Receipt({ data }: { data: api.WorkList }) {
  const saved = data.saved!;
  return (
    <SectionMessage appearance="success">
      <p>
        Saved <WorkLink id={saved.work_id} /> {saved.title} <State state={saved.state} />
        {saved.result && ` · ${saved.result}`} · Next step: {saved.next_step}
        {saved.no_undo && " · No Undo: this decision also changed the owner or the acceptance criteria, and Undo restores only the state."}
      </p>
      {saved.undo && (
        <Form data={data} action={saved.undo.route} end="undo" fields={Object.fromEntries(saved.undo.fields.map((f) => [f.name, f.value]))}>
          <Button type="submit">Undo · back to <State state={saved.undo.before} /></Button>
        </Form>
      )}
    </SectionMessage>
  );
}

// The list of Completed to-dos or of New requests. My actions shows the requests to the reader and no list of work.
function Work({ data }: { data: api.WorkList }) {
  if (data.work.length === 0) return <Text>{data.view === "completed" ? "No completed to-dos." : "No new requests."}</Text>;
  const name = (w: api.OpenWork) => <WorkName work={w} />;
  if (data.view === "completed") return <Table head={["To-do", "Completed"]} rows={data.work.map((w) => [name(w), w.changed])} />;
  return <Table head={["Request", "From", "Last change"]} rows={data.work.map((w) => [name(w), w.owner ?? "Nobody yet", w.changed])} />;
}

// An item on GitHub becomes a new request as a link. It keeps its GitHub number and its review on GitHub.
function AddFromGitHub({ data }: { data: api.WorkList }) {
  return (
    <details>
      <summary>Add from GitHub</summary>
      <Form data={data} action="/work/upstream" end="upstream">
        <Stack space="space.100" alignInline="start">
          <select name="kind" aria-label="Kind">
            <option value="issue">Issue</option>
            <option value="rfc">RFC</option>
            <option value="pull">Pull request</option>
          </select>
          <Textfield name="link" type="url" isRequired maxLength={256} placeholder="https://github.com/owner/repo/issues/12" aria-label="GitHub link" />
          <Textfield name="title" isRequired maxLength={300} placeholder="Title" aria-label="Title" />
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
          <Button type="submit">Add the request</Button>
        </Stack>
      </Form>
    </details>
  );
}

export default function WorkList({ data }: { data: api.WorkList }) {
  return (
    <Stack space="space.400">
      {data.saved && <Receipt data={data} />}

      {data.view !== "triage" && (
        <Inline space="space.200">
          {data.view === "actions" ? <Text weight="bold">Open</Text> : <a href="/?view=actions">Open</a>}
          {data.view === "completed" ? <Text weight="bold">Completed</Text> : <a href="/?view=completed">Completed</a>}
        </Inline>
      )}

      {data.view === "actions" && (
        <Stack space="space.200">
          {data.actions.map((a) => <Request key={a.id} a={a} data={data} />)}
          {data.actions.length === 0 && <Text>Nothing waits for you. <a href="/">Open the factory floor</a></Text>}
          {data.work.length > 0 && (
            <Text color="color.text.subtle">
              {data.work.length} other {data.work.length === 1 ? "item is" : "items are"} yours and need nothing from you now. <a href="/?mine=1">Show my work</a>
            </Text>
          )}
        </Stack>
      )}

      {data.view !== "actions" && <Work data={data} />}

      {data.can_add && data.view !== "completed" && (
        <Section title="Add work">
          <AddWork capture={data} />
          {data.view === "triage" && <AddFromGitHub data={data} />}
        </Section>
      )}

      {data.inventories.map((list) => (
        <details key={list.title}>
          <summary>{list.title} ({list.issues.length})</summary>
          <Text as="p" color="color.text.subtle">{list.status}</Text>
          {list.issues.map((issue) => <Text as="p" key={issue.number}><a href={issue.href}>#{issue.number}</a> {issue.title}</Text>)}
        </details>
      ))}
    </Stack>
  );
}
