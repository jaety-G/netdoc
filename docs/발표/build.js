// 넷닥 본선 발표 PPT (참고: DB 구현 발표 PDF의 흰 바탕·번호 제목·회색 표 스타일)
const pptxgen = require("pptxgenjs");
const path = require("path");
const OUT = process.argv[2] || "netdoc.pptx";
const IMG = __dirname;

const pres = new pptxgen();
pres.layout = "LAYOUT_16x9"; // 10 x 5.625 in
pres.title = "넷닥 네트워크 닥터";
pres.theme = { headFontFace: "맑은 고딕", bodyFontFace: "맑은 고딕" };

const INK = "222222", SUB = "595959", MUTE = "8C8C8C", RULE = "D9D9D9", HEAD = "E8E8E8", GRID = "C8C8C8";
const GREEN = "4E7A5C", GREEN2 = "A9C2B0";
const F = "맑은 고딕";

pres.defineSlideMaster({
  title: "CONTENT",
  background: { color: "FFFFFF" },
  objects: [{ line: { x: 0.4, y: 0.82, w: 9.2, h: 0, line: { color: RULE, width: 0.75 } } }],
  slideNumber: { x: 9.1, y: 5.2, w: 0.5, h: 0.25, fontFace: F, fontSize: 9, color: MUTE, align: "right" },
  placeholders: [],
});
pres.defineSlideMaster({ title: "PLAIN", background: { color: "FFFFFF" }, objects: [] });

function slide(title) {
  const s = pres.addSlide({ masterName: "CONTENT" });
  s.addText(title, { x: 0.4, y: 0.28, w: 9.2, h: 0.5, fontFace: F, fontSize: 22, bold: true, color: INK, margin: 0, isTextBox: true });
  return s;
}

// 글머리표: [["굵은 항목", ["하위", "하위"]], ...]
function bullets(s, items, x, y, w, h, big = 15, small = 12.5) {
  const runs = [];
  items.forEach(([head, subs]) => {
    runs.push({ text: head, options: { bullet: { indent: 14 }, fontSize: big, bold: true, color: INK, breakLine: true, paraSpaceBefore: 6 } });
    (subs || []).forEach((t) => runs.push({ text: t, options: { bullet: { indent: 14 }, indentLevel: 1, fontSize: small, color: SUB, breakLine: true, paraSpaceBefore: 2 } }));
  });
  runs[runs.length - 1].options.breakLine = false;
  s.addText(runs, { x, y, w, h, fontFace: F, valign: "top", margin: 0, isTextBox: true });
}

function table(s, head, rows, x, y, w, colW, opt = {}) {
  const fs = opt.fs || 11;
  const cell = (t, o = {}) => ({ text: String(t), options: { fontFace: F, fontSize: fs, color: INK, valign: "middle", margin: [3, 6, 3, 6], ...o } });
  const data = [head.map((h) => cell(h, { bold: true, fill: { color: HEAD }, align: "center" }))];
  rows.forEach((r) => data.push(r.map((c, i) => cell(c, (opt.right || []).includes(i) ? { align: "right" } : {}))));
  s.addTable(data, { x, y, w, colW, border: { type: "solid", pt: 0.75, color: GRID }, rowH: opt.rowH || 0.32, autoPage: false });
}

function note(s, text, y = 4.85) {
  s.addText(text, { x: 0.4, y, w: 9.2, h: 0.3, fontFace: F, fontSize: 10, color: MUTE, margin: 0, isTextBox: true });
}

// 구조도 상자 (참고 PDF 관계 스키마처럼: 굵은 이름 + 작은 설명)
function box(s, x, y, w, h, name, desc, o = {}) {
  s.addShape(pres.shapes.RECTANGLE, { x, y, w, h, fill: { color: o.fill || "FFFFFF" }, line: { color: o.line || "404040", width: o.bold ? 2 : 0.9 } });
  s.addText([
    { text: name, options: { bold: true, fontSize: o.fs || 12, color: INK, breakLine: !!desc } },
    ...(desc ? [{ text: desc, options: { fontSize: 9.5, color: SUB } }] : []),
  ], { x, y, w, h, fontFace: F, align: "center", valign: "middle", margin: 2, isTextBox: true });
}
function arrow(s, x1, y1, x2, y2, o = {}) {
  s.addShape(pres.shapes.LINE, {
    x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1), h: Math.abs(y2 - y1),
    flipH: x2 < x1, flipV: y2 < y1,
    line: { color: o.color || "404040", width: 1, dashType: o.dash ? "dash" : "solid", endArrowType: o.noHead ? undefined : "triangle" },
  });
}
function label(s, t, x, y, w = 1.2, align = "center") {
  s.addText(t, { x, y, w, h: 0.22, fontFace: F, fontSize: 9, color: MUTE, align, margin: 0, isTextBox: true });
}

const chartBase = {
  catAxisLabelFontFace: F, valAxisLabelFontFace: F, dataLabelFontFace: F, titleFontFace: F,
  catAxisLabelColor: SUB, valAxisLabelColor: MUTE, catAxisLabelFontSize: 10, valAxisLabelFontSize: 9,
  valGridLine: { color: "E5E5E5", size: 0.5 }, catGridLine: { style: "none" },
  showValue: true, dataLabelFontSize: 10, dataLabelColor: INK, showLegend: false,
};

// ---------------------------------------------------------------- 1. 표지
{
  const s = pres.addSlide({ masterName: "PLAIN" });
  s.addText("넷닥: 채팅으로 맡기는 와이파이 AI", { x: 0.5, y: 1.55, w: 9, h: 0.8, fontFace: F, fontSize: 32, bold: true, color: INK, align: "center", isTextBox: true });
  s.addText("말로 부탁하면 강의실마다 가장 알맞은 공유기에 연결하고 연결을 유지해 주는 네트워크 닥터", { x: 0.5, y: 2.4, w: 9, h: 0.4, fontFace: F, fontSize: 14, color: SUB, align: "center", isTextBox: true });
  s.addText("2026 안양대학교 AI 경진대회 본선 발표", { x: 0.5, y: 3.7, w: 9, h: 0.35, fontFace: F, fontSize: 12, color: INK, align: "center", isTextBox: true });
}

// ---------------------------------------------------------------- 2. 목차
{
  const s = slide("목차");
  const items = ["문제 정의", "설계", "구현", "검증 및 결과", "정리"];
  s.addText(items.map((t, i) => ({ text: `${i + 1}.  ${t}`, options: { breakLine: i < items.length - 1, paraSpaceAfter: 10 } })),
    { x: 2.2, y: 1.2, w: 5, h: 3, fontFace: F, fontSize: 18, color: INK, valign: "top", margin: 0, isTextBox: true });
}

// ---------------------------------------------------------------- 3. 1-1 문제
{
  const s = slide("1-1. 문제 정의: 와이파이는 '어느 공유기'의 문제");
  bullets(s, [
    ["학생이 겪는 문제", ["강의실마다 같은 와이파이 공유기가 여러 대", "Windows는 끊길 때까지 지금 공유기를 붙잡음"]],
    ["신호 세기로는 고를 수 없음", ["신호 94% 공유기 둘이 40Mbps와 66Mbps", "같은 공유기도 시간대에 따라 5.4~247.9Mbps"]],
    ["부탁은 끝이 없음", ["\"1시간 안 끊기게\", \"5분 뒤 맞춰 줘\", \"줌 켜지면\"…", "모드를 하나씩 만들어서는 다 담을 수 없음"]],
  ], 0.4, 1.1, 5.0, 3.9, 16, 13.5);
  table(s, ["실측 (학교 실제 PC)", "결과"], [
    ["공유기만 바꿈", "8.7 → 66.4Mbps"],
    ["같은 공유기 5GHz로", "1.0 → 30.3Mbps"],
    ["신호 94% 공유기 둘", "40.4 / 66.4Mbps"],
    ["속도 개선 성공 5번 중", "4번이 공유기 바꾸기"],
  ], 5.65, 1.2, 3.95, [2.05, 1.9], { rowH: 0.55, fs: 12 });
}

// ---------------------------------------------------------------- 4. 1-2 해결 방향
{
  const s = slide("1-2. 해결 방향: 정해진 모드 없이 채팅으로");
  table(s, ["학생 말 (예시)", "AI가 만든 작업 계획"], [
    ["5분 뒤 강의실 도착하니까 그때 세팅해 줘", "언제: 5분 뒤 → 무엇을: 밴딧 1순위 연결"],
    ["1시간 동안 절대 안 끊기게 해 줘", "얼마 동안: 1시간, 기준: 안정(엄격) → 연결 후 유지"],
    ["이 다운로드 끝날 때까지 제일 빠른 걸로", "얼마 동안: 받는 양이 줄 때까지, 기준: 속도"],
    ["줌 켜지면 알아서 안정적으로 해 줘", "언제: 줌이 켜지면(반복), 기준: 안정"],
    ["306호 가면 알려만 줘, 바꾸진 말고", "언제: 306호 공유기가 보이면 → 무엇을: 알림만"],
    ["인터넷이 안 돼", "무엇을: 고장 검사 C01~C10 → 처방"],
  ], 0.4, 1.05, 9.2, [3.9, 5.3], { rowH: 0.5, fs: 12 });
  note(s, "※ 넷닥은 칸(언제·무엇을·얼마 동안·기준·제한)과 실행기만 갖고, 생성형 AI가 말을 듣고 칸을 채움. 칸으로 못 만드는 부탁은 못 한다고 답함", 4.7);
}

// ---------------------------------------------------------------- 5. 2-1 시스템 구조
{
  const s = slide("2-1. 시스템 구조");
  s.addShape(pres.shapes.RECTANGLE, { x: 0.4, y: 1.0, w: 7.0, h: 3.5, fill: { color: "FFFFFF" }, line: { color: "A6A6A6", width: 0.75, dashType: "dash" } });
  label(s, "노트북 안 (127.0.0.1, 인터넷 없어도 동작)", 0.5, 1.05, 3.0, "left");
  box(s, 2.6, 1.25, 2.6, 0.5, "화면 (web)", "대화 + 실시간 모니터");
  arrow(s, 3.9, 1.75, 3.9, 1.95);
  box(s, 2.6, 1.95, 2.6, 0.5, "로컬 서버 (FastAPI)", "HTTP API · SSE");
  arrow(s, 3.3, 2.45, 2.0, 2.7); arrow(s, 4.5, 2.45, 5.8, 2.7);
  box(s, 0.7, 2.7, 2.6, 0.55, "비서 (assist)", "계획 · 실행기 · 밴딧", { bold: true });
  box(s, 4.5, 2.7, 2.6, 0.55, "고치기 (부가)", "검사 C01~C10 · 처방 P01~P25");
  arrow(s, 1.5, 3.25, 1.5, 3.5); arrow(s, 2.6, 3.25, 3.6, 3.5); arrow(s, 5.2, 3.25, 4.2, 3.5); arrow(s, 6.4, 3.25, 6.4, 3.5);
  box(s, 0.7, 3.5, 1.7, 0.55, "AI 계층", "Gemini · 로컬 · 규칙");
  box(s, 3.05, 3.5, 1.7, 0.55, "gateway", "허용 명령 · 백업", { bold: true });
  box(s, 5.4, 3.5, 1.7, 0.55, "저장 (SQLite)", "대화 · 측정 · 학습");
  label(s, "↓ PowerShell → Windows WLAN API", 2.6, 4.12, 2.6);
  arrow(s, 1.55, 4.05, 1.55, 4.7, { dash: true });
  box(s, 0.7, 4.7, 1.7, 0.42, "Gemini API (밖)", null, { line: "8C8C8C", fs: 10.5 });
  bullets(s, [
    ["PC 변경은 한 길", ["비서도 고치기도 gateway만 거침"]],
    ["AI는 판단만", ["AI에서 Windows로 가는 길 없음"]],
    ["밖으로 나가는 것", ["Gemini 대화, 속도 측정용 Cloudflare"]],
  ], 7.65, 1.05, 2.0, 2.6, 12, 10.5);
}

// ---------------------------------------------------------------- 6. 2-2 처리 흐름
{
  const s = slide("2-2. 채팅 한 번의 처리 흐름");
  const steps = [
    ["학생 말", "+ 지금 상황 요약"],
    ["AI가 계획 작성", "Gemini → 로컬 → 규칙"],
    ["계획 검사", "틀·범위 밖이면 거절"],
    ["실행기", "언제·무엇을·얼마 동안"],
    ["측정 · 학습", "RTT · jitter · loss"],
  ];
  const w = 1.6, gap = 0.3, y = 1.2;
  steps.forEach(([n, d], i) => {
    const x = 0.4 + i * (w + gap);
    box(s, x, y, w, 0.95, n, d, { bold: i === 1 || i === 2 });
    if (i < steps.length - 1) arrow(s, x + w, y + 0.475, x + w + gap, y + 0.475);
  });
  table(s, ["AI 상황", "누가 계획을 만드나", "기다리는 시간"], [
    ["와이파이 연결됨", "Gemini (무료 등급, flash-lite 계열)", "12초 안에 답 없으면 다음으로"],
    ["와이파이 끊김", "로컬 AI (Ollama + Gemma 4 E2B)", "노트북 안에서 바로"],
    ["AI가 둘 다 안 됨", "규칙 (quick_parse)", "즉시, 흔한 부탁만"],
  ], 0.4, 2.6, 9.2, [2.2, 4.0, 3.0], { rowH: 0.48, fs: 12 });
  note(s, "※ 오래 걸리거나 설정을 바꾸는 계획은 실행 전에 \"이렇게 할까요?\"로 한 번 확인받음. 진행·결과는 대화와 오른쪽 모니터에 바로 표시", 4.7);
}

// ---------------------------------------------------------------- 7. 2-3 AI 역할
{
  const s = slide("2-3. AI가 맡는 것과 아닌 것");
  table(s, ["일", "맡는 쪽", "이유"], [
    ["학생 말 → 작업 계획", "생성형 AI", "부탁이 끝이 없어 미리 다 만들 수 없음"],
    ["시간표 읽기", "생성형 AI (안 되면 규칙)", "형식이 제각각"],
    ["\"아까 왜 끊겼어?\" 답하기", "생성형 AI + 기록", "여러 기록을 엮어 설명"],
    ["연결 유지 중 옮길지 애매할 때", "생성형 AI + 측정", "상황마다 다름"],
    ["공유기 고르기", "밴딧 학습", "숫자 비교는 학습 모델이 정확·즉시, 인터넷 없이 됨"],
    ["연결이 나쁜지, 고장 판정", "규칙", "같은 입력에 같은 답"],
  ], 0.4, 1.05, 9.2, [2.8, 2.3, 4.1], { rowH: 0.5, fs: 12 });
  note(s, "※ 설계 원칙: 판정은 규칙, 추론은 AI. AI가 틀리거나 꺼져도 규칙으로 동작. Gemini에는 MAC 주소 대신 '아리관306호 1번 공유기' 같은 이름만 보냄", 4.7);
}

// ---------------------------------------------------------------- 8. 2-4 밴딧
{
  const s = slide("2-4. 공유기 고르기: 밴딧 학습");
  bullets(s, [
    ["톰슨 샘플링 (직접 구현)", ["강의실·시간대별로 공유기마다 점수 분포", "분포에서 하나씩 뽑아 가장 높은 공유기 선택", "기록이 없으면 신호 세기로 시작"]],
    ["연결한 뒤 실제로 재서 배움", ["ping 10번으로 RTT · jitter · packet loss (약 2초, 데이터 거의 안 씀)", "결과를 0~1점으로 바꿔 그 공유기 점수에 더함"]],
    ["왜 밴딧인가", ["기록이 하나씩 쌓이는 문제 → 지도학습보다 밴딧", "LLM이 직접 고르면 느리고 인터넷이 필요"]],
  ], 0.4, 1.05, 5.3, 3.8, 14, 12);
  box(s, 6.3, 1.2, 3.0, 0.6, "1. 고르기", "점수 분포에서 뽑기");
  arrow(s, 7.8, 1.8, 7.8, 2.15);
  box(s, 6.3, 2.15, 3.0, 0.6, "2. 연결 · 측정", "gateway → P24 공유기 고정", { bold: true });
  arrow(s, 7.8, 2.75, 7.8, 3.1);
  box(s, 6.3, 3.1, 3.0, 0.6, "3. 학습", "점수를 그 공유기에 더함");
  label(s, "↻ 다음 연결 때 1로", 6.3, 3.8, 3.0);
}

// ---------------------------------------------------------------- 9. 3-1 실행 화면
{
  const s = slide("3-1. 실행 화면");
  const iw = 7.6, ih = iw * 1288 / 2880;
  s.addImage({ path: path.join(IMG, "app_crop.png"), x: (10 - iw) / 2, y: 1.0, w: iw, h: ih, altText: "넷닥 화면: 왼쪽 대화, 오른쪽 실시간 모니터" });
  note(s, "왼쪽: \"1시간 동안 절대 안 끊기게 해 줘\" → 계획 확인 → 연결·유지 / 오른쪽: 지금 장소와 공유기, latency 선(색 = 상태), 공유기가 바뀐 순간 표시 (가상 캠퍼스)", 4.55);
}

// ---------------------------------------------------------------- 10. 3-2 문제와 해결
{
  const s = slide("3-2. 구현 중 문제와 해결");
  table(s, ["문제", "원인", "해결"], [
    ["AI가 네트워크 초기화(P22)를 제안", "공유기 응답이 없는데 AI가 위층(웹)을 원인으로 짚음", "규칙이 확인한 아래층 고장을 AI가 건너뛰면 받지 않음"],
    ["와이파이가 연결됐는데 로컬 AI로 감", "Gemini 실패와 연결 끊김을 구분 안 함", "연결돼 있으면 Gemini만, 실패하면 규칙"],
    ["목록 읽기 한 번 실패를 끊김으로 그림", "읽기 실패와 연결 끊김을 같은 값으로 처리", "실패한 순간은 건너뛰고 끊김으로 세지 않음"],
    ["다시 켜면 다른 장소 기록이 섞임", "오래전 작업을 그대로 이어 함", "켤 때 장소를 먼저 고르게 함"],
    ["잠들었다 깨면 연결 유지 중 끊김으로 셈", "잠든 시간을 측정 공백으로 봄", "깨어난 직후 측정은 끊김에서 뺌"],
  ], 0.4, 1.05, 9.2, [2.8, 3.2, 3.2], { rowH: 0.5, fs: 10.5 });
}

// ---------------------------------------------------------------- 11. 4-1 채팅 40개
{
  const s = slide("4-1. 채팅 부탁 40개 시험");
  s.addChart(pres.charts.BAR, [{ name: "처음 보는 40개", labels: ["연결됨 (Gemini)", "와이파이 끊김 (로컬 AI·규칙)"], values: [36, 34] }], {
    ...chartBase, x: 0.4, y: 1.0, w: 4.6, h: 3.4, barDir: "col", chartColors: [GREEN], barGapWidthPct: 90,
    valAxisMinVal: 0, valAxisMaxVal: 40, valAxisMajorUnit: 10, dataLabelPosition: "outEnd",
  });
  table(s, ["항목", "결과"], [
    ["목표", "40개 중 36개"],
    ["연결됨 (Gemini)", "36/40 (되물어서 맞음 2)"],
    ["와이파이 끊김", "34/40 (되물어서 맞음 4, 다시 재면 33)"],
    ["규칙을 고칠 때 본 40개", "40/40 · 40/40"],
  ], 5.4, 1.15, 4.2, [1.9, 2.3], { rowH: 0.36 });
  bullets(s, [["처음 보는 40개가 공정한 점수", ["규칙을 다 고친 뒤 만들고, 보고 고치지 않음", "줄임말·사투리·외국인 말투·못 하는 부탁 포함"]]], 5.4, 3.25, 4.2, 1.3, 12.5, 11);
  note(s, "단위: 맞은 부탁 수 (40개 중). 앱과 같은 길로 채점: 규칙 → AI → 계획 검사 → 되묻기", 4.6);
}

// ---------------------------------------------------------------- 12. 4-2 공유기
{
  const s = slide("4-2. 공유기를 바꾸면 달라지는 것");
  s.addChart(pres.charts.BAR, [{ name: "다운로드", labels: ["처음 (5GHz, 신호 81%)", "후보 1 (5GHz, 94%)", "후보 2 (2.4GHz, 94%)", "후보 3 (2.4GHz, 83%)"], values: [8.7, 66.4, 40.4, 12.1] }], {
    ...chartBase, x: 0.4, y: 1.0, w: 5.0, h: 3.4, barDir: "bar", chartColors: [GREEN], barGapWidthPct: 60,
    valAxisMinVal: 0, valAxisMaxVal: 80, dataLabelPosition: "outEnd", dataLabelFormatCode: "0.0", catAxisOrientation: "maxMin", catAxisLabelFontSize: 9.5,
  });
  table(s, ["306호 (85시행)", "속도", "연결 유지"], [
    ["신호 기준", "61.5Mbps", "88%"],
    ["밴딧 · 안정", "50.4Mbps", "100%"],
    ["밴딧 · 속도", "61.5Mbps", "88%"],
  ], 5.7, 1.15, 3.9, [1.9, 1.0, 1.0], { rowH: 0.36, right: [1, 2] });
  bullets(s, [["같은 와이파이, 공유기만 바꿔 약 7.6배", ["신호가 같은 94%여도 속도가 다름"]],
    ["밴딧 비교 (앞 반으로 고르고 뒤 반으로 채점)", ["속도 기준은 실제 최고 공유기를 고름", "안정 기준은 연결 유지 88% → 100%"]]], 5.7, 2.75, 3.9, 1.8, 12.5, 11);
  note(s, "단위: Mbps (ANYANG_UNIV, 학교 실제 PC). 밴딧 비교는 11/27 하루 기록이라 참고용", 4.6);
}

// ---------------------------------------------------------------- 13. 4-3 고장 고치기
{
  const s = slide("4-3. 고장 고치기: 실제 고장 검증");
  s.addChart(pres.charts.BAR, [{ name: "수리 성공률", labels: ["1차", "2차", "3차", "4차", "5차"], values: [83, 76, 88, 100, 100] }], {
    ...chartBase, x: 0.4, y: 1.0, w: 4.6, h: 3.4, barDir: "col", chartColors: [GREEN], barGapWidthPct: 70,
    valAxisMinVal: 0, valAxisMaxVal: 120, valAxisMajorUnit: 20, dataLabelPosition: "outEnd", dataLabelFormatCode: '0"%"',
  });
  table(s, ["회차", "고장", "원인 정확도 (규칙/AI)", "수리"], [
    ["1차", "8종", "7/7 · 5/7", "5/6"],
    ["3차", "21종", "18/19 · 15/19", "15/17"],
    ["5차", "21종", "19/20 · 19/20", "18/18"],
  ], 5.4, 1.15, 4.2, [0.6, 0.7, 1.9, 1.0], { rowH: 0.34, fs: 10.5 });
  bullets(s, [["5차: 정상 PC에 처방 제안 0, 원상복구 21/21", []],
    ["규칙보다 AI가 나았던 고장", ["F28 방화벽이 구글·유튜브만 막음: 규칙은 초기화까지 제안, AI는 추가 검사로 차단 규칙을 찾아 안내만"]]], 5.4, 2.6, 4.2, 2.0, 12.5, 11);
  note(s, "실제 PC(Intel AX211)에 고장을 만들고 → 진단 → 처방 → 되돌림. 회차마다 틀린 고장을 보고 규칙을 고침", 4.6);
}

// ---------------------------------------------------------------- 14. 5 정리
{
  const s = slide("5. 정리");
  s.addText("배운 점", { x: 0.5, y: 1.1, w: 4.2, h: 0.4, fontFace: F, fontSize: 18, bold: true, color: INK, margin: 0, isTextBox: true });
  s.addText("아쉬운 점", { x: 5.2, y: 1.1, w: 4.2, h: 0.4, fontFace: F, fontSize: 18, bold: true, color: INK, margin: 0, isTextBox: true });
  const col = (items, x) => s.addText(items.map((t, i) => ({ text: t, options: { bullet: { indent: 14 }, breakLine: i < items.length - 1, paraSpaceAfter: 16 } })),
    { x, y: 1.6, w: 4.3, h: 3.2, fontFace: F, fontSize: 14, color: SUB, valign: "top", margin: 0, isTextBox: true });
  col(["신호 세기로는 공유기를 고를 수 없음. 실제로 재서 배워야 함",
    "판정은 규칙, 추론은 AI로 나누니 AI가 틀려도 PC가 위험해지지 않음",
    "Gemini → 로컬 AI → 규칙 3단으로 와이파이가 끊겨도 대화가 이어짐"], 0.5);
  col(["수집 기록이 강의실 몇 곳, 하루치라 밴딧 비교는 참고용",
    "와이파이가 끊겼을 때 정확도가 33~34/40으로 연결됐을 때보다 낮음",
    "지금은 사용자가 Gemini 키를 직접 넣음. 사용자가 많아지면 중계 서버 필요"], 5.2);
}

// ---------------------------------------------------------------- 15. 감사
{
  const s = pres.addSlide({ masterName: "PLAIN" });
  s.addText("감사합니다", { x: 0.5, y: 1.9, w: 9, h: 0.8, fontFace: F, fontSize: 32, bold: true, color: INK, align: "center", isTextBox: true });
  s.addText("질문 받겠습니다", { x: 0.5, y: 2.75, w: 9, h: 0.4, fontFace: F, fontSize: 14, color: SUB, align: "center", isTextBox: true });
}

pres.writeFile({ fileName: OUT }).then((f) => console.log("written", f));
