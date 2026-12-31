// Test cases for src/vibekill/rules/javascript.yaml. Scanned by semgrep, never run.
// "ruleid: X" means the next line must be flagged by rule X; "ok: X" means it must not be.

// ruleid: vibekill-js-eval
eval(userInput);
// ruleid: vibekill-js-eval
const f = new Function("a", body);
// ok: vibekill-js-eval
eval("1 + 1");

// ruleid: vibekill-js-unsafe-html
el.innerHTML = userHtml;
// ruleid: vibekill-js-unsafe-html
document.write(markup);
// ruleid: vibekill-js-unsafe-html
const c = <div dangerouslySetInnerHTML={{__html: html}} />;
// ok: vibekill-js-unsafe-html
el.innerHTML = "<b>fixed</b>";
// ok: vibekill-js-unsafe-html
el.textContent = userText;

// ruleid: vibekill-js-shell-command-from-text
exec(`ls ${dir}`);
// ruleid: vibekill-js-shell-command-from-text
child_process.exec("ls " + dir);
// ok: vibekill-js-shell-command-from-text
execFile("ls", [dir]);
// ok: vibekill-js-shell-command-from-text
exec("ls -la");

// ruleid: vibekill-js-tls-check-disabled
process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
// ok: vibekill-js-tls-check-disabled
process.env.NODE_TLS_REJECT_UNAUTHORIZED = "1";

// ruleid: vibekill-js-sql-built-from-text
db.query(`SELECT * FROM t WHERE id = ${id}`);
// ruleid: vibekill-js-sql-built-from-text
db.query("SELECT * FROM t WHERE id = " + id);
// ok: vibekill-js-sql-built-from-text
db.query("SELECT * FROM t WHERE id = $1", [id]);

// ruleid: vibekill-js-token-in-local-storage
localStorage.setItem("access_token", token);
// ok: vibekill-js-token-in-local-storage
localStorage.setItem("theme", "dark");
