// Run in Codex functions.exec. The operator supplies the reviewed absolute helper
// path and exact checkout root. The helper is the only approved external command.
const run = await tools.exec_command({
  cmd: "/ABSOLUTE/TRUSTED/INSTALL/dbpedia-catalog github-read backend scan",
  workdir: "/ABSOLUTE/APPROVED/CONTRIBUTION-TRIAGE",
  tty: true, yield_time_ms: 1000, max_output_tokens: 16000
});
let response = run;
const packets = [];
let pending = "";
let ended = false;
try {
  while (true) {
    pending += response.output;
    if (pending.length > 20000) throw new Error("Oversized transport packet");
    const newline = pending.indexOf("\n");
    if (newline < 0) {
      if (response.exit_code !== undefined) throw new Error("Interrupted transport");
      response = await tools.write_stdin({session_id: run.session_id, chars: "", yield_time_ms: 1000, max_output_tokens: 16000});
      continue;
    }
    const packet = JSON.parse(pending.slice(0, newline));
    pending = pending.slice(newline + 1);
    if (packet.complete) {
      if ((!packets.length || packet.complete !== packets[0].capture) || packet.count !== packets.length) throw new Error("Invalid completion");
      packets.push(packet);
      while (response.exit_code === undefined) {
        response = await tools.write_stdin({session_id: run.session_id, chars: "", yield_time_ms: 1000, max_output_tokens: 16000});
        pending += response.output;
      }
      ended = true;
      if (response.exit_code !== 0 || pending.trim()) throw new Error("Unsuccessful completion");
      break;
    }
    if (packet.index !== packets.length || packets.length >= 257 ||
        !/^[a-f0-9]{64}$/.test(packet.capture) ||
        (packets.length && packet.capture !== packets[0].capture) || pending.trim()) {
      throw new Error("Mixed or out-of-order capture");
    }
    packets.push(packet);
    response = await tools.write_stdin({
      session_id: run.session_id, chars: "ack " + packet.capture + " " + packet.index + "\n",
      yield_time_ms: 1, max_output_tokens: 16000
    });
  }
} finally {
  if (!ended && run.session_id) {
    // Ctrl-C terminates this PTY's sender on parse errors or interruption.
    await tools.write_stdin({session_id: run.session_id, chars: "\u0003", yield_time_ms: 1000, max_output_tokens: 200});
  }
}
// Save and verify inside the sandbox. The helper has no filesystem destination.
const scratch = await tools.exec_command({
  cmd: "mktemp -d /private/tmp/kg-triage-capture-XXXXXXXX", max_output_tokens: 100
});
const directory = scratch.output.trim();
if (scratch.exit_code !== 0 || !/^\/private\/tmp\/kg-triage-capture-[A-Za-z0-9]+$/.test(directory)) {
  throw new Error("Cannot prepare sandboxed capture directory");
}
const lines = packets.map(packet => JSON.stringify(packet));
await tools.apply_patch(
  "*** Begin Patch\n*** Add File: " + directory + "/packets.jsonl\n" +
  lines.map(line => "+" + line).join("\n") + "\n*** End Patch\n"
);
const verified = await tools.exec_command({
  cmd: "python3 -B -I .agents/skills/contribution-manager/scripts/receive_capture.py " +
       directory + "/packets.jsonl " + directory + "/frame",
  workdir: "/ABSOLUTE/APPROVED/CONTRIBUTION-TRIAGE", max_output_tokens: 200
});
if (verified.exit_code !== 0) throw new Error("Capture verification failed");
store("triageCapture", directory + "/frame");
store("triageCaptureIdentity", JSON.parse(verified.output));
text({packets: packets.length, verified: true, capture: directory + "/frame"});
