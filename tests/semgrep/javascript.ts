// TypeScript is parsed separately from JavaScript, so a few cases are repeated here.

// ruleid: vibekill-js-eval
eval(userInput as string);
// ok: vibekill-js-eval
eval("1 + 1");
// ruleid: vibekill-js-unsafe-html
(el as HTMLElement).innerHTML = userHtml;
// ruleid: vibekill-js-sql-built-from-text
db.query(`SELECT * FROM t WHERE id = ${id}`);
// ok: vibekill-js-sql-built-from-text
db.query("SELECT * FROM t WHERE id = $1", [id]);
