import fs from "node:fs/promises";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { Workbook, SpreadsheetFile } from "@oai/artifact-tool";

const execFileAsync = promisify(execFile);
const outputDir = "C:/Users/cadcom.patos/.codex/visualizations/2026/12/01/01a232f0-4795-74f3-b201-38d55107c844/outputs/2026-12-01-remuneracao";
const python = "C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1130-1169-0_26.1130.1169.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe";
const helperPdf = "C:/Users/cadcom.patos/Downloads/liga-entrega-ajudantes-2026-11 (2).pdf";
const driverPdf = "C:/Users/cadcom.patos/Downloads/liga-entrega-motoristas-2026-11 (1).pdf";
const exampleXlsx = "C:/Users/cadcom.patos/Downloads/incentivo-2026-11.xlsx";

const extractionScript = String.raw`
import pdfplumber,json,re,unicodedata
from openpyxl import load_workbook
def norm(s): return ''.join(c for c in unicodedata.normalize('NFD',s.upper()) if unicodedata.category(c)!='Mn' and c.isalnum())
wb=load_workbook(r'${exampleXlsx}',data_only=True); ws=wb.active
refs=[]
for row in ws.iter_rows(min_row=2, values_only=True): refs.append((str(row[1] or ''),row[3],row[4] or ''))
files=[('Ajudante',r'${helperPdf}'),('Motorista',r'${driverPdf}')]
out=[]
for role,path in files:
 with pdfplumber.open(path) as pdf:
  for page in pdf.pages:
   for table in page.extract_tables():
    for r in table[1:]:
     name=r[1]; n=norm(name); candidates=[x for x in refs if n in norm(x[0]) or norm(x[0]) in n]; match=candidates[0] if len(candidates)==1 else ('',1,'')
     lines=r[4].splitlines() if r[4] else []
     ret=float(lines[0].replace('%','').replace(',','.'))/100 if lines and lines[0]!='-' else None
     clients=int(lines[-1].split('/')[-1]) if lines and '/' in lines[-1] else 0
     km_lines=r[6].splitlines() if r[6] else []
     km=float(km_lines[0].replace('%','').replace(',','.'))/100 if km_lines and km_lines[0]!='-' else None
     out.append({'funcao':role,'posicao':int(re.sub(r'\D','',r[0])),'nome':name,'filial':r[2],'rotas':int(r[3]),'devolucao':ret,'clientes':clients,'dispersao':km,'nota':int(r[8]),'nivel':match[1] or 1,'funcao_extra':match[2]})
print(json.dumps(out,ensure_ascii=False))`;
const { stdout } = await execFileAsync(python, ["-c", extractionScript], { env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
const rows = JSON.parse(stdout);

const wb = Workbook.create();
const resumo = wb.worksheets.add("Remuneração");
const fonte = wb.worksheets.add("Indicadores");
for (const sheet of [resumo, fonte]) sheet.showGridLines = false;

const navy = "#233B50", blue = "#336B87", pale = "#EAF2F8", amber = "#FFF2CC", green = "#008000", border = "#D9E2F3";
const currency = 'R$ #,##0.00;[Red](R$ #,##0.00);-';
const percent = "0.00%";

// Raw indicator source
fonte.getRange("B2:K2").merge();
fonte.getRange("B2").values = [["Indicadores de origem | Liga Entrega | Novembro 2026"]];
fonte.getRange("B3:K3").merge();
fonte.getRange("B3").values = [["Fonte: PDFs de ranking de motoristas e ajudantes. Nível e função extra vêm do exemplo de incentivo e devem ser conferidos antes do fechamento."]];
const sourceHeaders = [["Posição", "Colaborador", "Função", "Filial", "Rotas", "Clientes", "Devolução", "Dispersão KM", "Nota", "Nível", "Função extra"]];
fonte.getRange("B5:L5").values = sourceHeaders;
const sourceValues = rows.map(r => [r.posicao, r.nome, r.funcao, r.filial, r.rotas, r.clientes, r.devolucao, r.dispersao, r.nota, r.nivel, r.funcao_extra || ""]);
fonte.getRange(`B6:L${5 + rows.length}`).values = sourceValues;

// Payment model
resumo.getRange("B2:R2").merge();
resumo.getRange("B2").values = [["Remuneração da Entrega | Novembro 2026"]];
resumo.getRange("B3:R3").merge();
resumo.getRange("B3").values = [["Cálculo automático: cada meta batida paga o valor do nível. Função extra é adicionada uma vez no mês."]];
resumo.getRange("B5:C9").values = [["Parâmetro", "Valor"], ["Competência", "2026-11"], ["Devolução máxima", 0.014], ["Dispersão máxima", 0.10], ["Mínimo de rotas", 3]];
resumo.getRange("E5:F9").values = [["Parâmetro", "Valor"], ["Mínimo de clientes", 30], ["Motorista nível 1", 0], ["Motorista nível 2", 125], ["Motorista nível 3", 175]];
resumo.getRange("H5:I8").values = [["Parâmetro", "Valor"], ["Ajudante nível 1", 0], ["Ajudante nível 2", 75], ["Ajudante nível 3", 125]];
resumo.getRange("K5:L8").values = [["Parâmetro", "Valor"], ["Função extra nível 1", 100], ["Função extra nível 2", 200], ["Função extra nível 3", 280]];
resumo.getRange("N5:O8").values = [["Resumo", "Valor"], ["Total prêmio", null], ["Total função extra", null], ["Total a pagar", null]];

const start = 12, end = start + rows.length - 1;
const headers = [["Posição", "Colaborador", "Função", "Filial", "Nível", "Função extra", "Rotas", "Clientes", "Devolução", "Dispersão", "Meta devolução", "Meta dispersão", "Metas batidas", "Prêmio por meta", "Prêmio", "Adicional função", "Total a pagar", "Status"]];
resumo.getRange(`B${start}:S${start}`).values = headers;
const formulas = rows.map((_, index) => {
  const row = start + 1 + index;
  const sourceRow = 6 + index;
  return [
    `=Indicadores!B${sourceRow}`, `=Indicadores!C${sourceRow}`, `=Indicadores!D${sourceRow}`, `=Indicadores!E${sourceRow}`,
    `=Indicadores!K${sourceRow}`, `=Indicadores!L${sourceRow}`, `=Indicadores!F${sourceRow}`, `=Indicadores!G${sourceRow}`,
    `=Indicadores!H${sourceRow}`, `=Indicadores!I${sourceRow}`,
    `=IF(OR(G${row}<$C$9,H${row}<$F$6,I${row}=""),0,IF(I${row}<=$C$7,1,0))`,
    `=IF(OR(G${row}<$C$9,H${row}<$F$6,J${row}=""),0,IF(J${row}<=$C$8,1,0))`,
    `=K${row}+L${row}`,
    `=IF(C${row}="Motorista",INDEX($F$7:$F$9,E${row}),INDEX($I$6:$I$8,E${row}))`,
    `=M${row}*N${row}`,
    `=IFERROR(IF(F${row}="",0,INDEX($L$6:$L$8,VALUE(RIGHT(F${row},1)))),0)`,
    `=O${row}+P${row}`,
    `=IF(M${row}=2,"2 metas",IF(M${row}=1,"1 meta","Sem remuneração"))`,
  ];
});
resumo.getRange(`B${start + 1}:S${end}`).formulas = formulas;
resumo.getRange("O6").formulas = [[`=SUM(O${start + 1}:O${end})`]];
resumo.getRange("O7").formulas = [[`=SUM(P${start + 1}:P${end})`]];
resumo.getRange("O8").formulas = [[`=SUM(Q${start + 1}:Q${end})`]];

for (const sheet of [resumo, fonte]) {
  sheet.getRange("B2").format = { font: { name: "Arial", size: 14, bold: true, color: navy }, horizontalAlignment: "left", verticalAlignment: "center" };
  sheet.getRange("B2:R2").format.borders = { bottom: { style: "thin", color: blue } };
  sheet.getRange("B3").format = { font: { name: "Arial", size: 10, italic: true, color: "#5B6573" }, wrapText: true };
}
fonte.getRange("B5:L5").format = { fill: navy, font: { name: "Arial", size: 10, bold: true, color: "#FFFFFF" }, horizontalAlignment: "center", verticalAlignment: "center" };
fonte.getRange(`B6:L${5 + rows.length}`).format.font = { name: "Arial", size: 10 };
fonte.getRange(`B6:L${5 + rows.length}`).format.borders = { insideHorizontal: { style: "thin", color: border } };
fonte.getRange(`B6:B${5 + rows.length}`).format.horizontalAlignment = "center";
fonte.getRange(`F6:G${5 + rows.length}`).format.horizontalAlignment = "right";
fonte.getRange(`H6:I${5 + rows.length}`).format.numberFormat = percent;
fonte.getRange(`J6:J${5 + rows.length}`).format.numberFormat = "0";
fonte.freezePanes.freezeRows(5);

for (const range of ["B5:C5", "E5:F5", "H5:I5", "K5:L5", "N5:O5", `B${start}:S${start}`]) resumo.getRange(range).format = { fill: navy, font: { name: "Arial", size: 10, bold: true, color: "#FFFFFF" }, horizontalAlignment: "center", verticalAlignment: "center" };
for (const range of ["C6:C9", "F6:F9", "I6:I8", "L6:L8"]) resumo.getRange(range).format = { fill: amber, font: { name: "Arial", size: 10, color: "#0000FF" }, horizontalAlignment: "right" };
resumo.getRange("C7:C8").format.numberFormat = percent;
for (const range of ["F7:F9", "I6:I8", "L6:L8", "O6:O8", `N${start + 1}:Q${end}`]) resumo.getRange(range).format.numberFormat = currency;
resumo.getRange(`B${start + 1}:S${end}`).format.font = { name: "Arial", size: 10 };
resumo.getRange(`B${start + 1}:S${end}`).format.borders = { insideHorizontal: { style: "thin", color: border } };
resumo.getRange(`B${start + 1}:B${end}`).format.horizontalAlignment = "center";
resumo.getRange(`E${start + 1}:E${end}`).format = { fill: amber, font: { name: "Arial", size: 10, color: "#0000FF" }, horizontalAlignment: "center" };
resumo.getRange(`F${start + 1}:F${end}`).format = { fill: amber, font: { name: "Arial", size: 10, color: "#0000FF" } };
resumo.getRange(`G${start + 1}:H${end}`).format.horizontalAlignment = "right";
resumo.getRange(`I${start + 1}:J${end}`).format.numberFormat = percent;
resumo.getRange(`K${start + 1}:M${end}`).format.horizontalAlignment = "center";
resumo.getRange(`Q${start + 1}:Q${end}`).format.font = { name: "Arial", size: 10, bold: true };
resumo.getRange("N6:O8").format = { fill: pale, font: { name: "Arial", size: 10, bold: true, color: navy } };
resumo.getRange(`B${start + 1}:S${end}`).conditionalFormats.add("cellIs", { operator: "equal", formula: 0, format: { font: { color: "#808080" } } });
resumo.freezePanes.freezeRows(start);

for (const [sheet, widths] of [[resumo, [7, 35, 13, 11, 8, 24, 9, 10, 12, 12, 14, 14, 13, 16, 14, 16, 15, 20]], [fonte, [8, 36, 13, 11, 9, 10, 12, 13, 9, 8, 24]]]) {
  widths.forEach((width, index) => sheet.getCell(0, index + 1).format.columnWidth = width);
}
resumo.getRange(`B${start}:S${end}`).format.rowHeight = 18;
fonte.getRange(`B5:L${5 + rows.length}`).format.rowHeight = 18;

await wb.recalculate();
await fs.mkdir(outputDir, { recursive: true });
const out = await SpreadsheetFile.exportXlsx(wb);
await out.save(`${outputDir}/remuneracao-liga-entrega-2026-11.xlsx`);
const preview = await wb.render({ sheetName: "Remuneração", range: `B2:S${Math.min(end, 35)}`, scale: 1.25, format: "png" });
await fs.writeFile(`${outputDir}/preview-remuneracao.png`, new Uint8Array(await preview.arrayBuffer()));
console.log(JSON.stringify({ output: `${outputDir}/remuneracao-liga-entrega-2026-11.xlsx`, people: rows.length }));
