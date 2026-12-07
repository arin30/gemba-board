// Passkeys: "Sign in with a passkey" on the sign-in page and "Add a passkey" in Personal settings.
// The browser asks the device or the security key. The board checks each answer again (passkey.py).

const post = (path, fields) => fetch(path, { method: "POST", body: new URLSearchParams(fields) });

async function signIn(challenge) {
  const request = PublicKeyCredential.parseRequestOptionsFromJSON({
    challenge, rpId: location.hostname, userVerification: "required" });
  const answer = (await navigator.credentials.get({ publicKey: request })).toJSON();
  return post("/login/passkey", {
    id: answer.id, client_data: answer.response.clientDataJSON,
    authenticator_data: answer.response.authenticatorData, signature: answer.response.signature });
}

async function add(challenge, button) {
  const { account, user, csrf } = button.dataset;
  const request = PublicKeyCredential.parseCreationOptionsFromJSON({
    challenge,
    rp: { name: "Gemba board", id: location.hostname },
    user: { id: user, name: account, displayName: account },
    // The two kinds of signature that the board can check: ECDSA and RSA, each with SHA-256.
    pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -257 }],
    // The passkey must be found without an account name, and it must check its user.
    authenticatorSelection: { residentKey: "required", userVerification: "required" } });
  const answer = (await navigator.credentials.create({ publicKey: request })).toJSON();
  return post("/personal-settings/passkey", {
    csrf, label: document.getElementById("passkey-label").value,
    password: document.getElementById("passkey-password").value,
    id: answer.id, client_data: answer.response.clientDataJSON, public_key: answer.response.publicKey });
}

for (const button of document.querySelectorAll("[data-passkey]")) {
  const adds = button.dataset.passkey === "add";
  button.addEventListener("click", async () => {
    const note = document.getElementById("passkey-note");
    note.textContent = "";
    try {
      const challenge = (await (await post("/login/challenge", {})).json()).challenge;
      const reply = await (adds ? add(challenge, button) : signIn(challenge));
      if (!reply.ok) throw new Error(reply.status);
      location.assign(reply.url); // the board answered with the page to open
    } catch {
      // The same text for each cause: the person closed the question, the browser has no passkeys, or the board refused.
      note.textContent = adds ? "The passkey was not added. Check your password and try again." : "The passkey sign-in did not work. Try again, or use your password.";
    }
  });
}
