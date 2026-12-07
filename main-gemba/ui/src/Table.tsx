// The table and the work links that the pages share.
import type { ReactNode } from "react";
import DynamicTable from "@atlaskit/dynamic-table";
import type * as api from "./api";

// A table from plain cell values. The Atlassian table wants a key for each column, row and cell.
// A table with many columns gets `minWidth`. On a phone it then keeps that width, so its cells stay easy to read.
export function Table(props: { head: string[]; rows: ReactNode[][]; rowsPerPage?: number; minWidth?: string }) {
  return (
    // A wide table moves sideways on a phone, and the page does not.
    <div style={{ overflowX: "auto" }}>
      <div style={{ minWidth: props.minWidth }}>
        <DynamicTable
          head={{ cells: props.head.map((content) => ({ key: content, content })) }}
          rows={props.rows.map((cells, row) => ({ key: String(row), cells: cells.map((content, cell) => ({ key: props.head[cell], content })) }))}
          rowsPerPage={props.rowsPerPage}
        />
      </div>
    </div>
  );
}

export function WorkLink(props: { id: number; href?: string | null }) {
  return <a href={props.href ?? `/work/${props.id}`}>GF-{props.id}</a>;
}

// The number and the title of a work item, as links to its page. An item from GitHub names its place there too.
export function WorkName({ work }: { work: api.OpenWork }) {
  return (
    <>
      <WorkLink id={work.id} /> <a href={`/work/${work.id}`}>{work.title}</a>
      {work.upstream && <> · <a href={work.upstream_href!}>{work.upstream}</a></>}
    </>
  );
}
