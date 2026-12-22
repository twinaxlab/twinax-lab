// Brief DEC-C: the page side of three integration decisions. Pure helpers, tested in test/decc.test.js.

// A Dynamips router's bays (GET /lab/decc/slots): what a pick changes, as the set_slots op sends it. `was` is what each
// changed bay held, so the undo step is the same op the other way ("" = empty). null when nothing changes.
export function slotChanges(bays, picks) {
  const slots = {}, was = {};
  for (const b of bays || []) {
    const want = picks?.[b.slot];
    if (want === undefined || want === b.module) continue;
    slots[String(b.slot)] = want;
    was[String(b.slot)] = b.module;
  }
  return Object.keys(slots).length ? { slots, was } : null;
}

// One module as the picker lists it: "NM-4T (4 serial ports)", "Empty"; one kept only because the router has it says so.
export function moduleLabel(row) {
  if (!row?.module) return "Empty";
  const n = Number(row.ports) || 0;
  const kind = row.kind === "serial" ? "serial" : "Ethernet";
  const ports = n ? ` (${n} ${kind} port${n === 1 ? "" : "s"})` : "";
  return `${row.module}${ports}${row.kept ? ", kept as imported" : ""}`;
}

// A device made of several VMs (GET /lab/decc/parts): the consoles its menu lists, the control part first, each reached
// at /term/part. The control part is the device's own console, so it is not listed twice.
export function partConsoles(parts) {
  return (parts || []).filter((p) => !p.control).map((p) => ({ part: p.name, label: `${p.label} console` }));
}

// A console-login device's settings (GET /configs/decc/logins): what the form opens with. The user name is the saved one,
// else the vendor's public factory one; the password is never sent back, so it opens empty, and it is required until one
// is saved.
// A family whose way in is `enable` (IOS, ASA...) also keeps its enable secret, and one that types a licence its text
// (audit 12-13, D2-03): neither is sent back either. Such a device's login is optional: most have none at their console.
export function loginForm(info) {
  const loginOptional = !!info?.enable_asked;
  return { user: info?.user || info?.factory_user || "", password: "", enable: "", licence: "", loginOptional,
           noEnable: !!info?.no_enable, dropEnable: false, dropLicence: false,
           noPassword: !!info?.no_password, needsPassword: !info?.has_password && !loginOptional };
}
export function loginError(form) {
  const user = String(form.user || "").trim();
  if (!user && (!form.loginOptional || form.password)) return "A user name is required";
  if (form.needsPassword && !form.noPassword && !form.password) return "A password is required: the device asks for it at its console";
  return "";
}
// What Save sends: the login when it changed, the enable secret and licence when typed. null: nothing to save.
export function loginBody(form, info, node) {
  const body = { node };
  const user = String(form.user || "").trim();
  const renamed = user && user !== (info?.user || info?.factory_user || "");
  // "no password" (audit 12-13, D2-04: a login with an empty password could not be saved): sent when ticked anew, and with
  // every change of the user name while it stays ticked
  if (form.noPassword && (!info?.no_password || renamed)) Object.assign(body, { user, no_password: true });
  else if (!form.noPassword && (form.password || renamed)) Object.assign(body, { user, password: form.password });
  // an empty enable secret is one too (ASA 8 asks and takes Enter); null takes a saved one out again (D2-04)
  if (form.noEnable) { if (!info?.no_enable) body.enable = ""; }
  else if (form.dropEnable) body.enable = null;
  else if (form.enable) body.enable = form.enable;
  else if (info?.no_enable) body.enable = null;
  if (form.dropLicence) body.licence = null;
  else if (form.licence) body.licence = form.licence;
  return Object.keys(body).length > 1 ? body : null;
}
