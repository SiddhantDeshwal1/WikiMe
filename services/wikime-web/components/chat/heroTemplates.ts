/**
 * Personalized hero greeting resolution and rotating typewriter templates for /chat.
 */

const GENERIC_EMAIL_PREFIXES = new Set([
  'admin',
  'contact',
  'hello',
  'help',
  'info',
  'mail',
  'no-reply',
  'noreply',
  'support',
  'team',
  'user',
]);

function formatFirstNameToken(raw: string): string {
  const cleaned = raw.replace(/^[^a-zA-Z\p{L}]+|[^a-zA-Z\p{L}'-]+$/gu, '');
  if (!cleaned) return '';
  const firstChar = cleaned.charAt(0);
  const rest = cleaned.slice(1);
  // Preserve mixed-case names like "McKay", normalize all-lowercase or all-uppercase.
  if (cleaned === cleaned.toLowerCase() || cleaned === cleaned.toUpperCase()) {
    return firstChar.toUpperCase() + rest.toLowerCase();
  }
  return firstChar.toUpperCase() + rest;
}

/**
 * Resolves a warm first-name greeting from `displayName` or `email`, falling back to `"there"`.
 */
export function resolveHeroFirstName(displayName?: string | null, email?: string | null): string {
  const trimmedDisplay = displayName?.trim() ?? '';
  if (trimmedDisplay && !trimmedDisplay.includes('@')) {
    const tokens = trimmedDisplay.split(/\s+/).filter(Boolean);
    for (const token of tokens) {
      const formatted = formatFirstNameToken(token);
      if (formatted) return formatted;
    }
  }

  const emailSource =
    trimmedDisplay && trimmedDisplay.includes('@') ? trimmedDisplay : (email?.trim() ?? '');
  if (emailSource.includes('@')) {
    const localPart = emailSource.split('@')[0] ?? '';
    if (localPart && !GENERIC_EMAIL_PREFIXES.has(localPart.toLowerCase())) {
      const segments = localPart.split(/[._+\-]+/).filter(Boolean);
      for (const segment of segments) {
        const withoutDigits = segment.replace(/\d+/g, '');
        const formatted = formatFirstNameToken(withoutDigits);
        if (formatted) return formatted;
      }
    }
  }

  return 'there';
}

/**
 * Returns 100 concise, personalized prompt lines for the `/chat` typewriter hero.
 * Line 0 is always `"Hi ${name}, what's on your mind?"`.
 */
export function getPersonalizedHeroLines(name: string): string[] {
  const safeName = name.trim() || 'there';

  return [
    `Hi ${safeName}, what's on your mind?`,
    `Ready to revisit your notes, ${safeName}?`,
    'What are we recalling today?',
    'Ask across your saved memory',
    `Pick up a thought, ${safeName}`,
    'Which note should we pull up?',
    'Search your transcripts in seconds',
    'Connect an old idea to a new one',
    `What did you save last week, ${safeName}?`,
    'Every answer cites its source',
    'Turn scattered links into clarity',
    `Let's trace that thought, ${safeName}`,
    'Find the quote you almost forgot',
    'Recall decisions from past meetings',
    'Ask anything inside your vault',
    `Ready when you are, ${safeName}`,
    'Pull threads across your archive',
    'Which transcript holds the answer?',
    'Surface what matters from your notes',
    `What caught your eye recently, ${safeName}?`,
    'Bring back that half-remembered link',
    'Summarize a week of reading fast',
    'Check what you wrote about that',
    `Where should we dig in, ${safeName}?`,
    'Compare two ideas from your library',
    'Find the meeting note behind that plan',
    'Revisit a bookmark with full context',
    'Follow a topic across your recordings',
    `Need a quick refresh, ${safeName}?`,
    'Ask your past self a question',
    'Uncover patterns in your research',
    'Track down that exact citation',
    `What thread are we pulling, ${safeName}?`,
    'Jump back into your reading list',
    'Distill hours of audio into key points',
    'Look up your sharpest takeaways',
    'Verify a fact from your own files',
    `Let's find that detail, ${safeName}`,
    'Remember why you saved that link',
    'Explore ideas you captured on the go',
    'Bring old research back into focus',
    'See what your notes agree on',
    `Which project is top of mind, ${safeName}?`,
    'Retrieve the context you need now',
    'Turn voice memos into clear answers',
    'Spot connections across your clips',
    'Recall the action items from Tuesday',
    `Got a question for your archive, ${safeName}?`,
    'Pull up the source, skip the guesswork',
    'Revisit highlights from your readings',
    'Find where you first noted that',
    'Trace how an idea evolved over time',
    `What do you want to verify, ${safeName}?`,
    'Check your saved links in one place',
    'Surface key moments from transcripts',
    'Make sense of your growing library',
    'Look back at your sharpest drafts',
    `Looking for a saved insight, ${safeName}?`,
    'Connect notes from different months',
    'Pull the exact page you highlighted',
    'Refresh your memory before the call',
    'Ask across PDFs, clips, and memos',
    `What are we building today, ${safeName}?`,
    'Find the answer you already saved',
    'Keep every takeaway within reach',
    'Bridge yesterday’s notes with today',
    'Review what stood out to you most',
    `Let's check your library, ${safeName}`,
    'Hunt down that elusive reference',
    'Bring clarity to long transcripts',
    'Recall the story behind that link',
    'Check your notes before you decide',
    `Need help remembering something, ${safeName}?`,
    'Gather every mention of a topic',
    'Turn saved sparks into a plan',
    'See what you captured last month',
    'Find the snippet that proves the point',
    `What should we look up, ${safeName}?`,
    'Unpack your saved voice thoughts',
    'Keep the thread across every source',
    'Recall key takeaways without scrolling',
    'Pull evidence straight from your vault',
    `Ready for a fresh recall, ${safeName}?`,
    'Search what you read, heard, or wrote',
    'Find your own words on that subject',
    'Stitch together notes from any week',
    'Rediscover a gem from your archive',
    `What's worth revisiting today, ${safeName}?`,
    'Trace every claim back to its note',
    'Get grounded answers from your files',
    'Revisit the outline you sketched',
    'Find what changed since last time',
    `Let's surface the right note, ${safeName}`,
    'Ask a question, inspect the source',
    'Pull up that transcript highlight',
    'Turn old captures into fresh momentum',
    'Recall the details while they count',
    `Where did we leave off, ${safeName}?`,
    'Explore your second brain with citations',
    'One prompt across everything you saved',
  ];
}
