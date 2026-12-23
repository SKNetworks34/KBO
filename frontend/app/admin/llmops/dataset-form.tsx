"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { failText, send } from "./api";
import { capabilityLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type Mark = { start: number; end: number; mark: "masked" | "kept" | "date" };
type Turn = { role: "human" | "ai"; text: string; marks: Mark[]; status: string };
type Expected = { guard: string; capabilities: string[]; course_request: string };
type Preview = { question: Turn; history: Turn[]; model: boolean; roster_empty?: boolean; decision: Expected | null; capability_options: string[] };

export const PURPOSES: Record<string, string> = { classifier: "분류 모델용", answer: "답변용" };
export const SPLITS: Record<string, string> = { train: "학습용", test: "시험용" };
export const COURSES: Record<string, string> = { NONE: "해당 없음", NEW: "새 코스", EDIT: "코스 수정" };
const ROLES = { human: "사용자", ai: "AI" };
const MARKS = { masked: "가림", kept: "남긴 이름", date: "날짜" };

// 가린 곳과 남긴 곳을 보여 준다. 서버의 위치는 글자(코드 포인트) 기준이다.
function Marked({ turn }: { turn: Turn }) {
  const chars = Array.from(turn.text);
  const parts: ReactNode[] = [];
  let at = 0;
  for (const mark of turn.marks) {
    parts.push(chars.slice(at, mark.start).join(""),
      <mark key={mark.start} data-mark={mark.mark} title={MARKS[mark.mark]}>{chars.slice(mark.start, mark.end).join("")}<span className="sr-only">({MARKS[mark.mark]})</span></mark>);
    at = mark.end;
  }
  parts.push(chars.slice(at).join(""));
  return <>{parts}</>;
}

// 이름을 놓쳤을 수 있거나 모델이 꺼진 글은 사람이 꼭 읽게 표시한다.
const title = (text: string, turn: Turn) => <span>{text} {turn.status === "check" && <span className={styles.chip}>확인 필요</span>}</span>;

// 가린 표시가 붙은 글을 한 번만 보이고, [고치기]를 누르면 같은 자리가 입력칸이 된다.
// short 인 긴 글은 앞부분만 보인다. "확인 필요"인 글은 언제나 다 보인다.
function TextField({ label, name, turn, value, onChange, short, required, maxLength }: {
  label: string; name: string; turn: Turn; value: string; onChange: (text: string) => void; short?: boolean; required?: boolean; maxLength: number;
}) {
  const [editing, setEditing] = useState(false);
  const [full, setFull] = useState(false);
  if (editing || !turn.text) return <label>{title(label, turn)}
    <textarea autoFocus={editing} rows={3} required={required} maxLength={maxLength} value={value} onChange={event => onChange(event.target.value)} /></label>;
  const long = short && turn.status !== "check" && (turn.text.length > 120 || turn.text.split("\n").length > 3);
  return <div>
    <div className={styles.fieldHead}>{title(label, turn)}<button type="button" aria-label={`${name} 고치기`} onClick={() => setEditing(true)}>고치기</button></div>
    <p className={long && !full ? `${styles.marked} ${styles.clamp}` : styles.marked}><Marked turn={turn} /></p>
    {long && <button type="button" aria-expanded={full} onClick={() => setFull(open => !open)}>{full ? "접기" : "전체 보기"}</button>}
  </div>;
}

export function DatasetForm({ traceId, onClose }: { traceId: string; onClose: () => void }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [purpose, setPurpose] = useState("classifier");
  const [split, setSplit] = useState("");
  const [question, setQuestion] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [expected, setExpected] = useState<Expected>({ guard: "", capabilities: [], course_request: "NONE" });
  const [required, setRequired] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => {
    let live = true;
    send<Preview>("/api/admin/llmops/evals/dataset-items/preview/", "POST", { trace_id: traceId }).then(data => {
      if (!live) return;
      setPreview(data); setError("");
      setQuestion(data.question.text); setHistory(data.history.map(turn => turn.text));
      if (data.decision) setExpected(data.decision);
    }).catch(cause => { if (live) setError(failText(cause)); });
    return () => { live = false; };
  }, [traceId, attempt]);

  // 글을 고치면 다시 확인받는다.
  const edited = (apply: () => void) => { apply(); setConfirmed(false); setNotice(""); };
  const rejected = expected.guard === "NON_PASS";
  // 분류 모델이 고른 질문 종류만 먼저 보인다. 고르는 동안 칸이 옮겨 다니지 않게 처음 판정으로 나눈다.
  const picked = preview?.decision?.capabilities ?? [];
  const shown = preview?.capability_options.filter(name => picked.includes(name)) ?? [];
  const others = preview?.capability_options.filter(name => !picked.includes(name)) ?? [];
  const extra = rejected ? 0 : others.filter(name => expected.capabilities.includes(name)).length;
  const capability = (name: string) => <label key={name}>
    <input type="checkbox" checked={!rejected && expected.capabilities.includes(name)} onChange={event => edited(() => setExpected(row => ({
      ...row, capabilities: event.target.checked ? [...row.capabilities, name] : row.capabilities.filter(item => item !== name),
    })))} />{capabilityLabel(name)}</label>;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!preview || saving) return;
    setSaving(true); setError(""); setNotice("");
    try {
      const saved = await send<{ pii_status: string }>("/api/admin/llmops/evals/dataset-items/", "POST", {
        trace_id: traceId, purpose, split, pii_confirmed: confirmed, question,
        history: preview.history.map((turn, index) => ({ role: turn.role, content: history[index] })).filter(turn => turn.content.trim()),
        expected: purpose === "answer"
          ? { required_content: required.split("\n").map(line => line.trim()).filter(Boolean) }
          : rejected ? { guard: expected.guard, capabilities: [], course_request: "NONE" } : expected,
      });
      setConfirmed(false);
      setNotice(`${PURPOSES[purpose]} 데이터셋에 저장했어요. 개인정보 ${saved.pii_status}. 다시 저장하면 덮어써요.`);
    } catch (cause) { setError(failText(cause)); }
    finally { setSaving(false); }
  };

  return <section className={styles.dataset} aria-label="데이터셋에 추가" onKeyDown={event => event.stopPropagation()}>
    <div className={styles.sectionHead}>
      <h2 ref={heading} tabIndex={-1}>데이터셋에 추가</h2>
      <button type="button" onClick={onClose}>닫기</button>
    </div>
    {error && <div className={styles.error} role="alert"><p>{error}</p>
      {!preview && <button type="button" onClick={() => { setError(""); setAttempt(count => count + 1); }}>다시 시도</button>}</div>}
    {!preview ? !error && <p role="status">개인정보를 가린 미리보기를 만드는 중…</p> : <form onSubmit={submit}>
      <fieldset><legend>용도</legend><div className={styles.choices}>
        {Object.entries(PURPOSES).map(([value, label]) => <label key={value}>
          <input type="radio" name="purpose" checked={purpose === value} onChange={() => { setPurpose(value); setNotice(""); }} />{label}</label>)}
      </div></fieldset>
      <h3 className={styles.step}>① 글 확인</h3>
      {!preview.model && <p className={styles.error}>개인정보 분류 모델이 꺼져 있어 이름과 주소는 가려지지 않았을 수 있어요. 직접 확인해 주세요.</p>}
      {preview.model && preview.roster_empty && <p className={styles.error}>선수 명단이 비어 있어 선수 이름도 가려져요.</p>}
      <p className={styles.muted}>[이름]처럼 가린 글이에요. 남은 개인정보가 있으면 고쳐 주세요. 앞 대화를 고쳐서 비우면 저장에서 빠져요.</p>
      {preview.history.map((turn, index) => <TextField key={index} label={`앞 대화 · ${ROLES[turn.role]}`} name={`앞 대화 ${index + 1}`} turn={turn} short maxLength={20000}
        value={history[index] ?? ""} onChange={text => edited(() => setHistory(rows => rows.map((old, at) => at === index ? text : old)))} />)}
      <TextField label="질문" name="질문" turn={preview.question} required maxLength={4000} value={question} onChange={text => edited(() => setQuestion(text))} />
      <h3 className={styles.step}>② 정답</h3>
      {purpose === "classifier" ? <>
        <fieldset><legend>답변 여부</legend>
          <p className={styles.muted}>{preview.decision ? "분류 모델이 고른 값을 채웠어요. 틀렸으면 고쳐 주세요." : "남은 판정이 없어요. 직접 골라 주세요."}</p>
          <div className={styles.choices}>
            {[["PASS", "허용"], ["NON_PASS", "거절"]].map(([value, label]) => <label key={value}>
              <input type="radio" name="guard" required checked={expected.guard === value} onChange={() => edited(() => setExpected(row => ({ ...row, guard: value })))} />{label}</label>)}
          </div>
        </fieldset>
        <fieldset disabled={rejected}><legend>질문 종류{rejected && " (거절이면 비워요)"}</legend>
          {shown.length > 0 && <div className={styles.choices}>{shown.map(capability)}</div>}
          {others.length > 0 && <details open={!preview.decision || undefined}><summary>{shown.length ? "다른 종류" : "질문 종류"} {others.length}개{extra ? ` · ${extra}개 고름` : ""}</summary>
            <div className={styles.choices}>{others.map(capability)}</div></details>}
        </fieldset>
        <label>코스 요청<select disabled={rejected} value={rejected ? "NONE" : expected.course_request} onChange={event => edited(() => setExpected(row => ({ ...row, course_request: event.target.value })))}>
          {Object.entries(COURSES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
      </> : <label>꼭 들어가야 할 내용 (한 줄에 하나씩, 20줄까지)
        <textarea rows={4} required value={required} onChange={event => edited(() => setRequired(event.target.value))} /></label>}
      <h3 className={styles.step}>③ 저장</h3>
      <fieldset><legend>학습용인지 시험용인지</legend><div className={styles.choices}>
        {Object.entries(SPLITS).map(([value, label]) => <label key={value}>
          <input type="radio" name="split" required checked={split === value} onChange={() => { setSplit(value); setNotice(""); }} />{label}</label>)}
      </div></fieldset>
      <label className={styles.confirm}><input type="checkbox" required checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />개인정보가 남아 있지 않은지 확인했어요</label>
      <div className={styles.actions}><button type="submit" aria-disabled={saving}>{saving ? "저장하는 중…" : "저장"}</button></div>
      <p role="status" aria-live="polite" className={styles.status}>{notice}</p>
    </form>}
  </section>;
}
