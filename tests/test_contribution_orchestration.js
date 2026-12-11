// Exercise the exact documented orchestration with fragmented and interrupted tool responses.
const assert = require('assert').strict;
const fs = require('fs');
const path = require('path');
const source = fs.readFileSync(path.join(__dirname, '../docs/examples/receive-triage.js'), 'utf8');
const run = new Function('tools', 'store', 'text', 'return (async()=>{' + source + '})()');
async function exercise(interrupted) {
  const digest = 'a'.repeat(64);
  const packet = JSON.stringify({capture: digest, index: 0, count: 1, bytes: 1, sha256: digest, data: 'eA=='})+'\n';
  const responses = [
    {output: packet.slice(15), session_id: 7},
    {output: JSON.stringify({complete: digest, count: 1})+'\n', exit_code: 0}
  ];
  let cleaned = false, saved = false;
  const tools = {
    exec_command: async args => {
      if (args.tty) return {output: packet.slice(0, 15), session_id: 7};
      if (args.cmd.startsWith('mktemp')) return {output:'/private/tmp/kg-triage-capture-fixture\n',exit_code:0};
      return {output: JSON.stringify({capture_id:'b'.repeat(32)}),exit_code:0};
    },
    write_stdin: async args => {
      if (args.chars === '\u0003') {cleaned = true; return {output:'',exit_code:130};}
      if (interrupted && args.chars.startsWith('ack')) throw Error('interrupted');
      return responses.shift();
    },
    apply_patch: async () => {saved = true;}
  };
  if (interrupted) {
    await assert.rejects(run(tools,()=>{},()=>{}), /interrupted/);
    assert.equal(cleaned, true);
    assert.equal(saved, false);
  } else {
    await run(tools,()=>{},()=>{});
    assert.equal(saved, true);
    assert.equal(cleaned, false);
  }
}
(async()=>{await exercise(false);await exercise(true);console.log('2 orchestration regressions passed');})().catch(error=>{console.error(error);process.exitCode=1;});
