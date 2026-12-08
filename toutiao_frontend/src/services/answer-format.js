// Repair the common case where a model puts an entire numbered summary on one line.
// Fenced/inline code and tables are left untouched.
export function formatAnswerMarkdown(text) {
  let fenced = false;
  return (text || '').split('\n').map(line => {
    if (/^\s*(`{3,}|~{3,})/.test(line)) { fenced = !fenced; return line; }
    if (fenced || /^\s*\|/.test(line)) return line;
    const parts = line.split(/(`+[^`]*`+)/g);
    const prose = parts.filter((_, index) => index % 2 === 0).join(' ');
    const numbered = [...prose.matchAll(/(?:^|\s)(\d{1,2})[.、][ \t]+(?=\S)/g)];
    const sequential = numbered.length >= 2 && numbered.every((item, i) => i === 0 || Number(item[1]) === Number(numbered[i-1][1]) + 1);
    if (sequential) {
      for (let i = 0; i < parts.length; i += 2) {
        parts[i] = parts[i].replace(/\s+(?=\d{1,2}[.、][ \t]+\S)/g, '\n\n');
      }
    }
    for (let i = 0; i < parts.length; i += 2) {
      parts[i] = parts[i].replace(/^(#{1,3})(?=[^\s#])/,'$1 ');
      parts[i] = parts[i].replace(/(?<=[。！？\]])\s+(?=\*\*[^*\n]{2,50}\*\*(?:[：:]|\s))/g, '\n\n');
      parts[i] = parts[i].replace(/\s+(?:>|&gt;)\s*((?:注|说明)[：:])/g, '\n\n> $1');
      parts[i] = parts[i].replace(/^(?:>|&gt;)\s*((?:注|说明)[：:])/, '> $1');
    }
    return parts.join('');
  }).join('\n');
}
