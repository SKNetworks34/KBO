export type Line = { op: string; left: string; right: string };

export function lineDiff(left: string, right: string): Line[] {
  const a = left.split("\n"), b = right.split("\n");
  const rows: Line[] = [];
  const n = a.length, m = b.length;
  const dp = Array.from({ length: n + 1 }, () => Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) {
    dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  }
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { rows.push({ op: "equal", left: a[i], right: b[j] }); i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) { rows.push({ op: "delete", left: a[i], right: "" }); i++; }
    else { rows.push({ op: "insert", left: "", right: b[j] }); j++; }
  }
  while (i < n) { rows.push({ op: "delete", left: a[i], right: "" }); i++; }
  while (j < m) { rows.push({ op: "insert", left: "", right: b[j] }); j++; }
  return rows;
}

// 바뀐 줄 앞뒤 두 줄만 남기고, 같은 줄이 이어지는 나머지 구간은 한 묶음(배열)으로 접는다.
export function foldLines(lines: Line[]): (Line | Line[])[] {
  const rows: (Line | Line[])[] = [];
  lines.forEach((line, index) => {
    const near = lines.slice(Math.max(0, index - 2), index + 3).some(other => other.op !== "equal");
    const last = rows[rows.length - 1];
    if (near) rows.push(line);
    else if (Array.isArray(last)) last.push(line);
    else rows.push([line]);
  });
  return rows.map(row => Array.isArray(row) && row.length === 1 ? row[0] : row);
}
