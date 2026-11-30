// 사용자의 비밀번호를 정한다. 해시만 Cloudflare 저장소(KV)에 넣고, 비밀번호 자체는 어디에도 남기지 않는다.
//
//   node tools/set-password.mjs a@example.com              # 비밀번호를 직접 입력(화면에 안 보임)
//   node tools/set-password.mjs b@example.com --generate # 무작위 비밀번호를 만들어 한 번만 보여 줌
//   node tools/set-password.mjs a@example.com --local      # 로컬 개발용 저장소에 넣기
//   node tools/set-password.mjs a@example.com --temp 1234  # 임시 비밀번호(기본 48시간). 이걸로 로그인하면 비밀번호부터 바꾸게 해요
//   (--hours 72 로 기한을 바꿀 수 있어요. 만료됐거나 비밀번호를 잊었을 땐 같은 명령을 다시 실행하면 돼요)
//
// 꼭 본인 터미널에서 실행하세요(채팅에 붙여넣지 마세요). 12자 이상이어야 해요.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { hashPassword, MIN_PASSWORD } from "../lib/auth.js";
import { parseEmails } from "../lib/emails.js";

const here = dirname(fileURLToPath(import.meta.url)), root = join(here, "..");
const toml = readFileSync(join(root, "wrangler.toml"), "utf8");
const allowed = parseEmails(/ALLOWED_EMAILS\s*=\s*"([^"]*)"/.exec(toml)?.[1]);
const nsId = /\[\[kv_namespaces\]\][\s\S]*?id\s*=\s*"([^"]+)"/.exec(toml)?.[1];
const args = process.argv.slice(2), email = (args.find(a => a.includes("@")) || "").toLowerCase();
const generate = args.includes("--generate"), local = args.includes("--local");
const tempAt = args.indexOf("--temp"), temp = tempAt >= 0 ? args[tempAt + 1] : null;
const hoursAt = args.indexOf("--hours"), hours = hoursAt >= 0 ? Number(args[hoursAt + 1]) : 48;

if (!allowed.includes(email)) { console.error(`허용 목록(wrangler.toml 의 ALLOWED_EMAILS)에 없는 이메일이에요: ${email || "(없음)"}\n허용: ${allowed.join(", ")}`); process.exit(1); }

function ask(prompt) {   // 입력이 화면에 보이지 않게 받기
  return new Promise(resolve => {
    if (!process.stdin.isTTY) { let d = ""; process.stdin.on("data", c => d += c).on("end", () => resolve(d.split("\n")[0])); return; }
    process.stdout.write(prompt); process.stdin.setRawMode(true); process.stdin.resume(); process.stdin.setEncoding("utf8");
    let s = "";
    process.stdin.on("data", function on(ch) {
      for (const c of ch) {
        if (c === "\u0003") { process.stdout.write("\n"); process.exit(130); }
        if (c === "\r" || c === "\n") { process.stdin.setRawMode(false); process.stdin.pause(); process.stdin.off("data", on); process.stdout.write("\n"); return resolve(s); }
        if (c === "\u007f") s = s.slice(0, -1); else s += c;
      }
    });
  });
}
const random = () => { const a = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", b = crypto.getRandomValues(new Uint8Array(20)); return [...b].map(x => a[x % a.length]).join(""); };

let password;
if (temp) password = temp;
else if (generate) password = random();
else {
  password = await ask(`${email} 의 새 비밀번호(${MIN_PASSWORD}자 이상): `);
  if (password !== await ask("한 번 더: ")) { console.error("두 번 입력한 값이 달라요."); process.exit(1); }
}
if (!temp && password.length < MIN_PASSWORD) { console.error(`비밀번호는 ${MIN_PASSWORD}자 이상이어야 해요.`); process.exit(1); }

const rec = JSON.stringify({ ...(await hashPassword(password)), updated: new Date().toISOString(), ...(temp ? { temp: true, expires: Date.now() + hours * 3600_000 } : {}) });
const wrangler = join(root, "node_modules/.bin/wrangler");
const cmd = local ? ["kv", "key", "put", `pw:${email}`, rec, "--binding", "KEYS", "--local"] : ["kv", "key", "put", `pw:${email}`, rec, "--namespace-id", nsId];
try { execFileSync(wrangler, cmd, { cwd: root, stdio: ["ignore", "ignore", "inherit"] }); }
catch { console.error("저장하지 못했어요. 'wrangler login' 이 되어 있는지 확인하세요."); process.exit(1); }
console.log(`✓ ${email} 비밀번호를 ${local ? "로컬" : "Cloudflare"} 저장소에 저장했어요.`);
if (temp) console.log(`   임시 비밀번호는 ${hours}시간 동안만 쓸 수 있고, 이걸로 로그인하면 비밀번호부터 바꾸게 해요.`);
if (generate) console.log(`\n   만들어진 비밀번호(지금 한 번만 보여요): ${password}\n   안전한 방법으로 전달하고, 받은 사람은 로그인 후 '비밀번호 바꾸기'로 바꾸게 하세요.`);
