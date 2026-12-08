// The Plans page: the owner gives the factory a plan as files. GET /api/plans gives the data (project_routes.py).
// The board puts the files on the machine that runs the agents and adds one work item. The plan session of the
// item reads the files and asks its questions in My actions.
import { useState } from "react";
import Button from "@atlaskit/button/new";
import Heading from "@atlaskit/heading";
import Lozenge from "@atlaskit/lozenge";
import { Stack, Text } from "@atlaskit/primitives/compiled";
import TextArea from "@atlaskit/textarea";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { Table, WorkLink } from "./Table";

export default function Plans({ data }: { data: api.Plans }) {
  const [names, setNames] = useState<string[]>([]);
  const [sending, setSending] = useState(false);
  return (
    <Stack space="space.400">
      {/* The browser sends the files itself: a form with files cannot go through fetch with a text body. */}
      <form method="post" action="/plans" encType="multipart/form-data" onSubmit={() => setSending(true)}>
        <input type="hidden" name="csrf" value={data.csrf} />
        <input type="hidden" name="key" value={data.key} />
        <Stack space="space.200">
          <Text>Give the factory your plan in the form that you have it: a document, slides, a picture, a spreadsheet or text. The factory reads it and asks you its questions in My actions. Then it splits the plan into work items.</Text>
          <label style={{ display: "block", padding: token("space.400"), textAlign: "center", cursor: "pointer", border: `2px dashed ${token("color.border.bold")}`, borderRadius: token("radius.large"), background: token("elevation.surface.sunken") }}>
            <Stack space="space.100" alignInline="center">
              <Text weight="bold">{names.length ? names.join(", ") : "Choose the files of the plan"}</Text>
              <Text color="color.text.subtle">Word, PowerPoint, PDF, pictures, Markdown and each other format. As many as 20 files.</Text>
              <input type="file" name="files" multiple onChange={(event) => setNames([...(event.target.files ?? [])].map((file) => file.name))} />
            </Stack>
          </label>
          <label>
            <Text weight="medium">Name of the plan (optional)</Text>
            <Textfield name="title" maxLength={200} />
          </label>
          <label>
            <Text weight="medium">Note for the factory (optional)</Text>
            <TextArea name="note" minimumRows={3} placeholder="What the plan is for, and what the factory must know that the files do not tell." />
          </label>
          <div><Button type="submit" appearance="primary" isLoading={sending}>Give the plan to the factory</Button></div>
        </Stack>
      </form>
      <Stack space="space.150">
        <Heading size="medium" as="h2">Plans that the factory has</Heading>
        {data.plans.length === 0 ? (
          <Text color="color.text.subtle">No plan yet.</Text>
        ) : (
          <Table
            head={["Item", "Plan", "State", "Uploaded"]}
            rows={data.plans.map((plan) => [
              <WorkLink id={plan.id} />,
              <a href={`/work/${plan.id}`}>{plan.title}</a>,
              <Lozenge>{plan.state}</Lozenge>,
              new Date(plan.created_at).toLocaleString(),
            ])}
          />
        )}
      </Stack>
    </Stack>
  );
}
