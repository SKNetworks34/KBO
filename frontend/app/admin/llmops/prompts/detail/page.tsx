"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { failText, fmtCost, fmtMs, fmtNum, fmtTime, load, send } from "../../api";
import { PromptName } from "../../ui";
import { releaseLabel } from "@/lib/tool-labels";
import { lineDiff, type Line } from "../diff";
import { Playground } from "../playground";
import styles from "../page.module.css";

type Version = { version: number; labels: string[]; updated_at: string; commit_message: string; prompt: string; variables: string[]; calls: number; avg_latency_ms: number | null; cost: number; thumbs_down: number };
type Detail = { name: string; production_version: number | null; versions: Version[] };
type Preview = { current_version: number | null; target_version: number; label: string; current_prompt: string; target_prompt: string; warning: string };

function Diff({ lines }: { lines: Line[] }) {
  return <table className={styles.diff}><tbody>{lines.map((line, index) => <tr key={index} className={styles[line.op as "delete" | "insert"] || undefined}><td>{line.left}</td><td>{line.right}</td></tr>)}</tbody></table>;
}

function DetailPage() {
  const name = useSearchParams().get("name") || "";
  const [data, setData] = useState<Detail | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [draft, setDraft] = useState("");
  const [editing, setEditing] = useState(false);
  const [saveDiff, setSaveDiff] = useState<Line[] | null>(null);
  const [commit, setCommit] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [diffLines, setDiffLines] = useState<Line[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const previewSeq = useRef(0);
  const [notice, setNotice] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const compare = useRef<HTMLElement>(null);
  const versionList = useRef<HTMLUListElement>(null);

  useEffect(() => {
    const el = dialog.current;
    if (!el) return;
    // showModal 은 첫 초점 대상(맨 아래 확정 버튼)으로 스크롤하므로 제목으로 옮긴다.
    if (preview && !el.open) { el.showModal(); el.querySelector("h2")?.focus(); }
    if (!preview && el.open) el.close();
  }, [preview]);
  // 비교를 열면 누른 버튼과 입력칸이 사라지므로 비교 영역으로 초점을 옮긴다.
  useEffect(() => { if (saveDiff) compare.current?.focus(); }, [saveDiff]);

  const reload = useCallback(async () => {
    const next = await load<Detail>(`/api/admin/llmops/prompts/item/?name=${encodeURIComponent(name)}`);
    setData(next);
    setSelected(current => current ?? next.versions[0]?.version ?? null);
    return next;
  }, [name]);

  useEffect(() => {
    if (!name) return;
    queueMicrotask(() => { void reload().catch(cause => setError(cause instanceof ApiError && cause.status === 503 ? "Langfuse가 설정되지 않았어요." : failText(cause))); });
  }, [name, reload]);

  const current = data?.versions.find(row => row.version === selected) || data?.versions[0];

  const showDiff = () => {
    const leftRow = data?.versions.find(row => String(row.version) === left);
    const rightRow = data?.versions.find(row => String(row.version) === right);
    if (!leftRow || !rightRow) return;
    setDiffLines(lineDiff(leftRow.prompt, rightRow.prompt));
  };

  const openPromote = async (label: "production" | "staging") => {
    if (!current || busy) return;
    const seq = ++previewSeq.current;
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await load<Preview>(`/api/admin/llmops/prompts/item/preview/?name=${encodeURIComponent(name)}&version=${current.version}&label=${label}`);
      if (seq === previewSeq.current) setPreview(next); // a newer version pick or preview wins
    } catch (cause) { setError(failText(cause)); }
    finally { setBusy(false); }
  };

  const confirmPromote = async () => {
    if (!preview || busy) return;
    setBusy(true); setError("");
    try {
      await send("/api/admin/llmops/prompts/item/labels/", "POST", { name, version: preview.target_version, labels: [preview.label] });
      setPreview(null); await reload(); setNotice(`v${preview.target_version} 버전을 ${releaseLabel(preview.label)}으로 적용했어요.`);
      // 사용 중이 된 버전은 누른 버튼이 사라지므로 초점을 버전 목록에 둔다.
      if (preview.label === "production") versionList.current?.querySelector<HTMLButtonElement>('[aria-current="true"]')?.focus();
    } catch (cause) { setError(failText(cause)); }
    finally { setBusy(false); }
  };

  const startSave = () => {
    if (!current) return;
    setSaveDiff(lineDiff(current.prompt, draft));
  };

  const save = async () => {
    setBusy(true); setError(""); setNotice("");
    try {
      await send("/api/admin/llmops/prompts/item/versions/", "POST", { name, prompt: draft, commit_message: commit });
      setEditing(false); setSaveDiff(null); setCommit(""); await reload(); setNotice("새 버전을 저장했어요.");
    } catch (cause) { setError(failText(cause)); }
    finally { setBusy(false); }
  };

  return <main>
    <Link href="/admin/llmops/prompts" className={styles.back}>← 프롬프트 목록</Link>
    <header className={styles.detailHead}><h2>{name ? <PromptName name={name} /> : "프롬프트"}</h2></header>
    {error && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{notice}</p>
    {data && current && <div className={styles.split}>
      <ul ref={versionList} className={styles.versions}>{data.versions.map(row => <li key={row.version}><button type="button" aria-current={row.version === current.version} onClick={() => { previewSeq.current++; setSelected(row.version); setEditing(false); setSaveDiff(null); }}>
        v{row.version} {row.labels.map(releaseLabel).join(", ")} · {fmtNum(row.calls)}회
      </button></li>)}</ul>
      <section>
        <p className={styles.muted}>{fmtTime(current.updated_at)} · {current.commit_message || "변경 메모 없음"} · 평균 응답 시간 {fmtMs(current.avg_latency_ms)} · 비용 {fmtCost(current.cost)} · 아쉬워요 {fmtNum(current.thumbs_down)}</p>
        <div className={styles.row}>
          <Link className={styles.btn} href={`/admin/llmops?tab=traces&prompt=${encodeURIComponent(name)}&version=${current.version}`}>이 버전의 대화</Link>
          {/* disabled 는 초점을 body 로 떨어뜨려 창을 닫은 뒤 돌아올 곳이 없어지므로 aria-disabled 로 막는다. */}
          {!current.labels.includes("production") && <button type="button" aria-disabled={busy} onClick={() => void openPromote("production")}>사용 중으로 적용</button>}
          <button type="button" aria-disabled={busy} onClick={() => void openPromote("staging")}>시험용으로 적용</button>
          {data.production_version && data.production_version !== current.version && <button type="button" aria-disabled={busy} onClick={() => void openPromote("production")}>이 버전으로 되돌리기</button>}
          <button type="button" onClick={() => { setDraft(current.prompt); setEditing(true); setSaveDiff(null); }}>편집</button>
        </div>
        {!editing && <pre className={styles.pre}>{current.prompt}</pre>}
        {editing && !saveDiff && <div className={styles.stack}><textarea aria-label="프롬프트 내용" value={draft} onChange={event => setDraft(event.target.value)} /><button type="button" onClick={startSave}>저장 전 변경 비교</button></div>}
        {saveDiff && <section ref={compare} tabIndex={-1} aria-label="저장 전 변경 비교">
          <Diff lines={saveDiff} />
          <label className={styles.stack}>변경 메모 <input value={commit} onChange={event => setCommit(event.target.value)} /></label>
          <button type="button" disabled={busy || !commit.trim()} onClick={() => void save()}>새 버전 저장</button>
        </section>}
        {data.versions.length > 1 && <div className={styles.filters}>
          <label>이전 버전 <select value={left} onChange={event => setLeft(event.target.value)}><option value="">선택</option>{data.versions.map(row => <option key={row.version} value={row.version}>{row.version}</option>)}</select></label>
          <label>새 버전 <select value={right} onChange={event => setRight(event.target.value)}><option value="">선택</option>{data.versions.map(row => <option key={row.version} value={row.version}>{row.version}</option>)}</select></label>
          <button type="button" disabled={!left || !right || busy} onClick={showDiff}>줄 단위 변경 비교</button>
        </div>}
        {diffLines && <Diff lines={diffLines} />}
        <Playground name={name} versions={data.versions.map(row => row.version)} initialVersion={current.version} />
      </section>
    </div>}
    <dialog ref={dialog} className={styles.dialog} aria-labelledby="promote-title" onClose={() => setPreview(null)}>
      {preview && <>
        <h2 id="promote-title" tabIndex={-1}>{releaseLabel(preview.label)}으로 적용 확인</h2>
        <p className={styles.warn}>{preview.warning || "답변 동작 변경 — EVALUATION_CRITERIA.md 절차 필요"}</p>
        <p>현재 {releaseLabel(preview.label)} 버전 {preview.current_version ?? "없음"} → 바뀔 버전 {preview.target_version}</p>
        <Diff lines={lineDiff(preview.current_prompt, preview.target_prompt)} />
        <div className={styles.row}>
          <button type="button" aria-disabled={busy} onClick={() => void confirmPromote()}>확정</button>
          <button type="button" onClick={() => setPreview(null)}>취소</button>
        </div>
      </>}
    </dialog>
  </main>;
}

export default function PromptDetailPage() {
  return <Suspense fallback={<p role="status">불러오는 중…</p>}><DetailPage /></Suspense>;
}
