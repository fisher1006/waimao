import fs from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const artifactToolEntry = require.resolve("@oai/artifact-tool");
const { SpreadsheetFile, Workbook } = await import(pathToFileURL(artifactToolEntry).href);

const [outputPath] = process.argv.slice(2);
if (!outputPath) throw new Error("Missing output path");
const input = JSON.parse(await new Promise((resolve, reject) => {
  let raw = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => { raw += chunk; });
  process.stdin.on("end", () => resolve(raw));
  process.stdin.on("error", reject);
}));

const workbook = Workbook.create();
const sheet = workbook.worksheets.add("企业线索");
const headers = [
  "企业名称", "官网", "搜索地区（未核验）", "行业/产品", "公开业务邮箱", "公开业务电话",
  "线索分", "评分依据", "网页证据词", "企业信息来源", "联系方式来源", "采集时间", "跟进状态",
];
const keys = [
  "company", "website", "location", "industry", "public_business_email", "public_business_phone",
  "score", "score_reason", "evidence", "source_url", "contact_source_url", "collected_at", "status",
];
const values = [headers, ...input.leads.map((lead) => keys.map((key) => lead[key] ?? ""))];
sheet.getRangeByIndexes(0, 0, values.length, headers.length).values = values;
sheet.getRange("A1:M1").format = {
  fill: "#235347", font: { bold: true, color: "#FFFFFF" }, wrapText: true,
  verticalAlignment: "center",
};
sheet.getRange(`A1:M${Math.max(values.length, 2)}`).format.wrapText = true;
sheet.getRange(`G2:G${Math.max(values.length, 2)}`).format.numberFormat = "0";
sheet.getRange("A:A").format.columnWidth = 28;
sheet.getRange("B:B").format.columnWidth = 32;
sheet.getRange("C:F").format.columnWidth = 24;
sheet.getRange("G:G").format.columnWidth = 10;
sheet.getRange("H:H").format.columnWidth = 44;
sheet.getRange("I:I").format.columnWidth = 48;
sheet.getRange("J:K").format.columnWidth = 46;
sheet.getRange("L:L").format.columnWidth = 26;
sheet.getRange("M:M").format.columnWidth = 16;
sheet.freezePanes.freezeRows(1);
if (values.length > 1) {
  sheet.tables.add(`A1:M${values.length}`, true, "Leads");
}
await fs.mkdir(path.dirname(outputPath), { recursive: true });
const file = await SpreadsheetFile.exportXlsx(workbook);
await file.save(outputPath);
