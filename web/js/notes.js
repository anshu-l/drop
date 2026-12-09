// Shared text and links become a .txt note (FR-8). Pure.

function pad(n) { return String(n).padStart(2, '0'); }

export function noteFromShare({ title = '', text = '', url = '' } = {}, now = new Date()) {
  title = (title || '').trim();
  text = (text || '').trim();
  url = (url || '').trim();
  if (!title && !text && !url) return null;
  const lines = [];
  if (title) lines.push(title);
  if (text && text !== title) lines.push(text);
  if (url && !text.includes(url)) lines.push(url);
  const body = lines.join('\n\n') + '\n';
  const stamp = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}.${pad(now.getMinutes())}.${pad(now.getSeconds())}`;
  const label = (title || (url ? 'Link' : 'Note')).replace(/[\\/:\n\r\t]/g, ' ').replace(/\s+/g, ' ').slice(0, 60).trim();
  const name = `${label || 'Note'} ${stamp}.txt`;
  const size = new TextEncoder().encode(body).length;
  return { kind: 'note', name, size, type: 'text/plain', lastModified: now.getTime(), noteText: body };
}
