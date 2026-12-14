// Parses the one-box "Describe yourself" text into roles, skills, graduation year and degree, in the browser.
// Only words the user typed are returned; nothing is guessed. The backend also reads the same text (as
// about_text) with its own skill alias map / Gemini, so anything missed here can still be picked up there.

const INTERN_RE = /\b(intern(?:ship)?s?|trainee|apprentice(?:ship)?|co-?op|summer analyst)\b/i;
const ROLE_NOUN_RE = /\b(engineer(?:ing)?|developer|development|sde|swe|analyst|analytics|scientist|science|designer|design|marketing|product|research|consultant|manager|management|finance|sales|operations|devops|qa|testing|security|ml|ai|data|frontend|front-end|backend|back-end|full[- ]?stack|mobile|android|ios|cloud|hr|content|writer|ux|ui)\b/i;
const FILLER_RE = /^(?:i(?:'m| am)?|looking|seeking|searching|want(?:ing)?|interested|in|for|an?|some|the|to|work|as|me|my|role|roles|position|positions|opportunit(?:y|ies)|either|and|or)\b\s*/i;
const SKILL_LEAD_RE = /\b(?:skills?|technologies|tech stack|stack|tools?|know|knows|familiar with|experienced? (?:in|with)|proficient (?:in|with)|good at|using|languages?)\s*[:\-]?\s*/i;
const YEAR_RE = /\b(?:grad(?:uat\w*)?|batch|class of|passing out|pass(?:ing)?|expected|final year|year)\D{0,20}?(20[2-3]\d)\b|\b(20[2-3]\d)\s*(?:grad\w*|batch|pass\w*)\b/i;
const ANY_YEAR_RE = /\b(202[4-9]|203[0-2])\b/;
const DEGREE_RE = /\b(b\.?\s?tech|b\.?e\.?|b\.?sc|bca|bba|b\.?com|m\.?\s?tech|m\.?e\.?|m\.?sc|mca|mba|m\.?s\.?|ph\.?d|diploma)\b/i;
// Common skills written without a lead-in ("Python, SQL, React"). Matched case-insensitively as whole words.
const KNOWN_SKILLS = ['Python', 'Java', 'JavaScript', 'TypeScript', 'C++', 'C#', 'C', 'Go', 'Rust', 'Kotlin', 'Swift', 'Dart',
  'R', 'SQL', 'MySQL', 'PostgreSQL', 'MongoDB', 'React', 'Angular', 'Vue', 'Next.js', 'Node.js', 'Express', 'Django', 'Flask',
  'FastAPI', 'Spring', 'Flutter', 'HTML', 'CSS', 'Tailwind', 'Git', 'Docker', 'Kubernetes', 'AWS', 'GCP', 'Azure', 'Linux',
  'Excel', 'Power BI', 'Tableau', 'Pandas', 'NumPy', 'TensorFlow', 'PyTorch', 'scikit-learn', 'Machine Learning',
  'Deep Learning', 'NLP', 'Statistics', 'Figma', 'DSA', 'Data Structures', 'Algorithms', 'REST', 'GraphQL', 'Firebase',
  'Spark', 'Hadoop', 'MATLAB', 'SolidWorks', 'AutoCAD', 'Photoshop', 'SEO'];

const STOP = new Set(['a', 'an', 'the', 'for', 'seeking', 'looking', 'searching', 'want', 'wanting', 'in', 'as', 'student', 'am', 'i', "i'm", 'im', 'some', 'my', 'to', 'of', 'with', 'and', 'or', 'an', 'batch', 'year', 'final', 'interested', 'apply', 'applying', 'find', 'paid', 'unpaid', 'remote', 'summer', 'winter']);
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const SKILL_PATTERNS = KNOWN_SKILLS.map((s) => [s, new RegExp(`(^|[^\\w+#.])${esc(s)}(?![\\w+#])`, 'i')]);

function tidy(s) {
  let t = s.trim().replace(/^[-*•\s]+|[.:;!\s]+$/g, '');
  let prev;
  do { prev = t; t = t.replace(FILLER_RE, ''); } while (t !== prev);
  return t.trim();
}

/** @returns {{roles: string[], skills: string[], gradYear: number|null, degree: string|null}} */
export function parseQuick(text) {
  const src = String(text || '');
  const roles = [];
  const skills = [];
  const add = (list, v) => { if (v && !list.some((x) => x.toLowerCase() === v.toLowerCase())) list.push(v); };

  // Roles: the words just before an intern-word ("marketing internship"), or a role noun in a list that ends in one
  // ("SDE or data analyst internships" -> "SDE intern", "data analyst internship").
  const sentences = src.split(/[.\n;!?]+/);
  for (const sentence of sentences) {
    const m = sentence.match(INTERN_RE);
    if (!m) continue;
    const noun = /internships?/i.test(m[1]) ? 'intern' : m[1].toLowerCase().replace(/s$/, '');
    for (const part of sentence.split(/,|\/|\bor\b|\band\b|&/i)) {
      const im = part.match(INTERN_RE);
      const before = (im ? part.slice(0, im.index) : part).trim().split(/\s+/).filter(Boolean);
      const kept = [];
      for (let i = before.length - 1; i >= 0 && kept.length < 4; i -= 1) {
        const w = before[i].replace(/[^\w+#.-]/g, '');
        if (!w || STOP.has(w.toLowerCase()) || /^\d/.test(w)) break;
        kept.unshift(w);
      }
      if (!kept.length) {
        if (im && /summer analyst|trainee|apprentice/i.test(im[1])) add(roles, im[1]);  // a role on its own
        continue;
      }
      const phrase = kept.join(' ');
      if (im) add(roles, `${phrase} ${im[1].toLowerCase().replace(/internships/, 'internship')}`);
      else if (ROLE_NOUN_RE.test(kept[kept.length - 1])) add(roles, `${phrase} ${noun}`);
    }
  }

  // Skills: anything after a lead-in ("skills: …", "know …"), plus known skill names anywhere.
  for (const sentence of sentences) {
    const lead = sentence.match(SKILL_LEAD_RE);
    if (!lead) continue;
    const rest = sentence.slice(lead.index + lead[0].length);
    for (const part of rest.split(/,|\/|\band\b|&/i)) {
      const s = tidy(part);
      if (s && s.split(/\s+/).length <= 3 && !INTERN_RE.test(s) && !/\d{4}/.test(s)) add(skills, s);
    }
  }
  for (const [name, re] of SKILL_PATTERNS) if (re.test(src)) add(skills, name);

  const y = src.match(YEAR_RE) || src.match(ANY_YEAR_RE);
  const gradYear = y ? Number(y[1] || y[2]) : null;
  const d = src.match(DEGREE_RE);
  return { roles, skills: skills.filter((s) => !roles.some((r) => r.toLowerCase() === s.toLowerCase())), gradYear, degree: d ? d[0] : null };
}
