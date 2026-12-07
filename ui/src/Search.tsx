// The Search page (/search). GET /api/search gives the data (work_routes.py, api_search). The search field is in the top
// bar of each page (Shell.tsx). A work ID in the field opens the item, so this page shows the search by title only.
import { useState, type CSSProperties, type ReactNode } from "react";
import Button from "@atlaskit/button/new";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { State } from "./Floor";

const SHORT = 10; // the found items before "Show all"

const plainList: CSSProperties = { listStyle: "none", padding: 0, margin: 0 };

// One line of the list: the name of the item as a link, a grey line below it, and its state at the right.
function Line(props: { href: string; title: string; note: string; children?: ReactNode }) {
  return (
    <li style={{ margin: 0, padding: `${token("space.100")} 0`, borderBottom: `1px solid ${token("color.border")}` }}>
      <Inline space="space.150" alignBlock="center" spread="space-between">
        <Stack space="space.025">
          <a href={props.href} style={{ overflowWrap: "anywhere" }}>{props.title}</a>
          <Text size="small" color="color.text.subtle">{props.note}</Text>
        </Stack>
        {/* The state keeps its full width when a long name goes to a second line. */}
        <div style={{ flexShrink: 0 }}>{props.children}</div>
      </Inline>
    </li>
  );
}

export default function Search({ data }: { data: api.Search }) {
  const [all, setAll] = useState(false);
  return (
    <Stack space="space.300">
      {!data.q ? (
        <Text>Type a work ID, such as GF-42, or words from a title.</Text>
      ) : data.work.length === 0 ? (
        <Text>No work matches "{data.q}".</Text>
      ) : (
        <>
          <Text color="color.text.subtle">Found for "{data.q}": {data.work.length}</Text>
          <ul style={plainList}>
            {(all ? data.work : data.work.slice(0, SHORT)).map((w) => (
              <Line key={w.id} href={`/work/${w.id}`} title={w.title} note={[`GF-${w.id}`, w.upstream, w.owner ?? "No owner", w.changed].filter(Boolean).join(" · ")}>
                <State state={w.state} />
              </Line>
            ))}
          </ul>
          {data.work.length > SHORT && !all && <div><Button onClick={() => setAll(true)}>Show all {data.work.length}</Button></div>}
        </>
      )}
    </Stack>
  );
}
