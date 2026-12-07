// The Personal settings page (/personal-settings). GET /api/personal-settings gives the data (account_routes.py). The choices
// apply to the reader only, on each project. The board shows each time in the time zone that the reader chooses.
import { useEffect } from "react";
import Button from "@atlaskit/button/new";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { card, Section } from "./Floor";
import { Form } from "./WorkItem";

function Passkeys({ data }: { data: api.PersonalSettings }) {
  // The sign-in page uses the same script (templates/passkey.js). It finds the button "Add a passkey" one time,
  // so the page loads it after the first draw.
  useEffect(() => {
    const script = document.createElement("script");
    script.src = "/login/passkey.js";
    document.body.append(script);
    return () => script.remove();
  }, []);
  return (
    <Section title="Passkeys">
      <Text color="color.text.subtle">Sign in with your fingerprint, your face, the PIN of your device or a security key. Your password stays valid.</Text>
      {data.passkeys.map((passkey) => (
        <div key={passkey.remove.fields[0].value} style={card}>
          <Inline space="space.200" alignBlock="center" spread="space-between" shouldWrap>
            <Stack space="space.050">
              <Text weight="medium">{passkey.label}</Text>
              <Text size="small" color="color.text.subtle">Added {passkey.added}</Text>
            </Stack>
            <Form form={passkey.remove} csrf={data.csrf} />
          </Inline>
        </div>
      ))}
      <details>
        <summary>Add a passkey</summary>
        <div style={{ paddingTop: token("space.150") }}>
          <Stack space="space.100">
            <label>
              <Text size="small" weight="medium" color="color.text.subtle">Name of the new passkey</Text>
              <Textfield id="passkey-label" maxLength={40} placeholder="Desktop" />
            </label>
            <label>
              <Text size="small" weight="medium" color="color.text.subtle">Your password</Text>
              <Textfield id="passkey-password" type="password" autoComplete="current-password" />
            </label>
            <Inline space="space.100" alignBlock="center" shouldWrap>
              <Button data-passkey="add" data-account={data.user} data-user={data.passkey_user} data-csrf={data.csrf}>Add a passkey</Button>
              <span id="passkey-note" role="status" />
            </Inline>
          </Stack>
        </div>
      </details>
    </Section>
  );
}

export default function PersonalSettings({ data }: { data: api.PersonalSettings }) {
  return (
    <div style={{ maxWidth: "28rem" }}>
      <Stack space="space.400">
        {data.saved && (
          <SectionMessage appearance="success" title={`Saved: ${data.saved}`}>
            {data.undo && <Form form={data.undo} csrf={data.csrf} />}
          </SectionMessage>
        )}
        <Section title="Display">
          {/* A field takes its start value one time. The key makes the form new after a save, so it shows the saved choices. */}
          <Form key={data.form.fields.map((field) => field.value).join()} form={data.form} csrf={data.csrf} />
          <Text size="small" color="color.text.subtle">{data.changed ? `Last changed ${data.changed}` : "Not changed yet"}</Text>
        </Section>
        <Passkeys data={data} />
      </Stack>
    </div>
  );
}
