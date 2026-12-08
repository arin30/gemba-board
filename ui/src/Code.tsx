// The Code page: the files of the project's repository on the machine that runs the agents.
// GET /api/code gives the data (project_routes.py, api_code). The page shows one copy of the repository: the copy
// of the work branch as it is on GitHub, or the local worktree of one agent session. The reader can change a file.
import { useState } from "react";
import Button from "@atlaskit/button/new";
import Lozenge from "@atlaskit/lozenge";
import SectionMessage from "@atlaskit/section-message";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";

const address = (copy: string, path = "") => `/code?copy=${encodeURIComponent(copy)}${path ? `&path=${encodeURIComponent(path)}` : ""}`;
const mono = { fontFamily: token("font.family.code"), fontSize: "0.85rem" };

// Sends one command to the board. Returns the text of the problem, or "" when the board did it.
async function command(path: string, csrf: string, fields: Record<string, string> = {}) {
  const response = await fetch(path, { method: "POST", headers: { accept: "application/json" }, body: new URLSearchParams({ csrf, key: crypto.randomUUID(), ...fields }) });
  if (response.ok) return "";
  return (await response.json().catch(() => null))?.detail ?? `The board answered ${response.status}.`;
}

// What a copy holds that GitHub does not have, in words.
function difference(copy: api.CodeCopy) {
  if (copy.ahead === 0 && copy.changed === 0) return "the same as GitHub";
  const parts = [];
  if (copy.ahead) parts.push(`${copy.ahead} commit${copy.ahead === 1 ? "" : "s"}`);
  if (copy.changed) parts.push(`${copy.changed} changed file${copy.changed === 1 ? "" : "s"}`);
  return `${parts.join(" and ")} not on GitHub`;
}

function Copies({ data }: { data: api.Code }) {
  return (
    <Inline space="space.100" shouldWrap alignBlock="center">
      {data.copies.map((copy) => (
        // A tab for each copy. The line under a tab marks the copy that the page shows.
        <a key={copy.name} href={address(copy.name)} aria-current={copy.name === data.shown ? "page" : undefined}
          style={{ padding: `${token("space.075")} ${token("space.150")}`, textDecoration: "none", fontWeight: copy.name === data.shown ? 700 : 400,
            borderBottom: `3px solid ${copy.name === data.shown ? token("color.border.selected") : "transparent"}` }}>
          {copy.name === "github" ? `On GitHub: ${data.branch}` : `Local: ${copy.name}`}
        </a>
      ))}
    </Inline>
  );
}

// The folders and files of one folder. The page shows one folder at a time, as GitHub does.
function Files({ data, folder, open }: { data: api.Code; folder: string; open: (folder: string) => void }) {
  const inside = data.files.filter((file) => file.startsWith(folder));
  const folders = [...new Set(inside.filter((file) => file.slice(folder.length).includes("/")).map((file) => file.slice(folder.length).split("/")[0]))];
  const files = inside.filter((file) => !file.slice(folder.length).includes("/"));
  const changed = (start: string) => data.changed.some((file) => file === start || file.startsWith(start + "/"));
  const row = { display: "flex", gap: token("space.100"), alignItems: "center", padding: `${token("space.050")} 0` };
  return (
    <Stack space="space.0">
      {folder && (
        <div style={row}>
          <a href="#" onClick={(event) => { event.preventDefault(); open(folder.replace(/[^/]+\/$/, "")); }}>← {folder}</a>
        </div>
      )}
      {folders.map((name) => (
        <div key={name} style={row}>
          <a href="#" onClick={(event) => { event.preventDefault(); open(`${folder}${name}/`); }}>{name}/</a>
          {changed(folder + name) && <Lozenge appearance="moved">Local</Lozenge>}
        </div>
      ))}
      {files.map((file) => (
        <div key={file} style={row}>
          <a href={address(data.shown, file)} style={{ fontWeight: file === data.path ? 700 : 400 }}>{file.slice(folder.length)}</a>
          {changed(file) && <Lozenge appearance="moved">Local</Lozenge>}
        </div>
      ))}
    </Stack>
  );
}

function File({ data }: { data: api.Code }) {
  const file = data.file!;
  // The text that the reader edits; null while the reader only reads.
  const [draft, setDraft] = useState<string | null>(null);
  const [source, setSource] = useState(false);
  const [problem, setProblem] = useState("");
  const [saving, setSaving] = useState(false);
  const onGitHub = data.shown === "github";

  async function save() {
    setSaving(true);
    const failed = await command("/api/code/save", data.csrf, { copy: data.shown, path: data.path, text: draft! });
    setSaving(false);
    setProblem(failed);
    if (!failed) {
      setDraft(null);
      dispatchEvent(new Event("refresh"));
    }
  }

  return (
    <Stack space="space.150">
      <Inline space="space.100" alignBlock="center" shouldWrap spread="space-between">
        <Text weight="bold">{data.path}</Text>
        {draft === null && !file.binary && !file.too_large && (
          <Inline space="space.100">
            {file.html !== null && <Button onClick={() => setSource(!source)}>{source ? "Show formatted" : "Show source"}</Button>}
            <Button appearance="primary" onClick={() => { setDraft(file.text); setProblem(""); }}>Edit</Button>
          </Inline>
        )}
      </Inline>
      {problem && <SectionMessage appearance="error" title="The file is not saved"><p>{problem}</p></SectionMessage>}
      {file.binary ? (
        <Text>This file is not text. The page cannot show it.</Text>
      ) : file.too_large ? (
        <Text>This file is larger than 1 MB. The page does not show it.</Text>
      ) : draft !== null ? (
        <Stack space="space.100">
          <textarea aria-label={`The text of ${data.path}`} value={draft} onChange={(event) => setDraft(event.target.value)} spellCheck={false}
            style={{ ...mono, width: "100%", minHeight: "60vh", boxSizing: "border-box", padding: token("space.150"), color: token("color.text"), background: token("elevation.surface.sunken"), border: `1px solid ${token("color.border.input")}`, borderRadius: token("radius.small") }} />
          <Text color="color.text.subtle">
            {onGitHub
              ? `A save makes one commit on the branch ${data.branch} and sends it to GitHub at once.`
              : `A save changes the file only in the worktree of ${data.shown}. The agent of that session gets the change.`}
          </Text>
          <Inline space="space.100">
            <Button appearance="primary" isLoading={saving} onClick={save}>{onGitHub ? "Save to GitHub" : "Save in the local copy"}</Button>
            <Button onClick={() => { setDraft(null); setProblem(""); }}>Cancel</Button>
          </Inline>
        </Stack>
      ) : file.html !== null && !source ? (
        // The board escaped the text of the file before it added the formatting (chat_format.py).
        <div className="help-text" dangerouslySetInnerHTML={{ __html: file.html }} />
      ) : (
        <pre style={{ ...mono, margin: 0, padding: token("space.150"), overflowX: "auto", background: token("elevation.surface.sunken"), borderRadius: token("radius.small") }}>{file.text}</pre>
      )}
    </Stack>
  );
}

export default function Code({ data }: { data: api.Code }) {
  // The folder that the list shows. It starts at the folder of the open file.
  const [folder, setFolder] = useState(data.path.includes("/") ? data.path.replace(/[^/]+$/, "") : "");
  const [problem, setProblem] = useState("");
  const [pulling, setPulling] = useState(false);
  const shown = data.copies.find((copy) => copy.name === data.shown);

  async function pull() {
    setPulling(true);
    setProblem(await command("/api/code/pull", data.csrf));
    setPulling(false);
    dispatchEvent(new Event("refresh"));
  }

  return (
    <Stack space="space.200">
      <Inline space="space.150" alignBlock="center" shouldWrap>
        <Text weight="bold">{data.repository || "No repository"}</Text>
        {shown && <Lozenge appearance={shown.ahead + shown.changed ? "moved" : "success"}>{difference(shown)}</Lozenge>}
        {shown && <Text color="color.text.subtle">Commit {shown.commit}</Text>}
        {data.repository && <Button isLoading={pulling} onClick={pull}>{data.copies.length ? "Pull from GitHub" : "Pull the project"}</Button>}
      </Inline>
      {data.error && <SectionMessage appearance="error" title="The files did not load"><p>{data.error}</p></SectionMessage>}
      {problem && <SectionMessage appearance="error" title="The pull failed"><p>{problem}</p></SectionMessage>}
      {!data.error && data.repository && data.copies.length === 0 && (
        <SectionMessage title="The project is not on this machine yet">
          <p>Push “Pull the project”. The board then gets the branch {data.branch} of {data.repository} from GitHub.</p>
        </SectionMessage>
      )}
      <Copies data={data} />
      {data.copies.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "minmax(14rem, 1fr) 3fr", gap: token("space.300"), alignItems: "start" }}>
          <Files data={data} folder={folder} open={setFolder} />
          {/* A new file is a new part, so the text of an edit does not go to another file. */}
          {data.file ? <File key={`${data.shown}/${data.path}`} data={data} /> : <Text color="color.text.subtle">Choose a file.</Text>}
        </div>
      )}
    </Stack>
  );
}
