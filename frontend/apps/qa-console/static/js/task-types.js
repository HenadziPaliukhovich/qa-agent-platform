// The six task types: their form fields, their results and the step that follows.
const TITLE = { name: 'title', label: 'Title', placeholder: 'Buy chip packs', required: true, maxlength: 300 };
const REQUIREMENT = {
  name: 'requirement_text', label: 'Requirement', kind: 'text', required: true, file: true,
  placeholder: 'Users can buy chips by card or through the app store. A failed payment shows how to try again.',
};
const CRITERIA = {
  name: 'acceptance_criteria', label: 'Acceptance criteria', hint: 'One per line', kind: 'lines',
  placeholder: 'Player can pay by card\nA purchase above the daily limit is blocked',
};
const NUMBERS = { name: 'observed_results', label: 'Test results', kind: 'numbers', parts: ['passed', 'failed', 'blocked'] };
const DEFECTS = {
  name: 'open_defects', label: 'Open defects', hint: 'One per line, with the severity', kind: 'lines',
  placeholder: 'BUG-17 high: chips are credited twice after a retry',
};
const NOTES = { name: 'notes', label: 'Notes', kind: 'text', placeholder: 'Anything else that matters' };

export const TASK_TYPES = {
  requirements_analysis: {
    label: 'Requirements analysis',
    hint: 'Unclear wording, gaps, risks and questions, before development starts',
    fields: [TITLE, REQUIREMENT, CRITERIA],
    example: {
      title: 'Buy chip packs',
      requirement_text: 'Players buy chip packs by card. A failed payment shows a clear error. Purchases stop at the daily limit.',
      acceptance_criteria: ['Player can pay by card', 'A purchase above the daily limit is blocked'],
    },
  },
  test_case_generation: {
    label: 'Test cases',
    hint: 'Test cases with steps and expected results, ready for Jira, TestRail or Xray',
    fields: [TITLE, REQUIREMENT, CRITERIA, { name: 'coverage_gaps', label: 'Extra points to cover', hint: 'One per line', kind: 'lines' }],
    example: {
      title: 'Upload an avatar',
      requirement_text: 'A user uploads a profile picture. PNG and JPG are accepted, up to 5 MB. The user can remove the picture.',
      acceptance_criteria: ['A picture of 5 MB is accepted', 'Other formats are rejected with a message'],
    },
  },
  manual_test_case_review: {
    label: 'Test case review',
    hint: 'Structure, clarity, duplicates and missing cases in the test cases that you have',
    fields: [
      TITLE,
      {
        name: 'test_cases', label: 'Test cases to review', kind: 'text', required: true, file: true, tall: true,
        placeholder: 'TC-1 Pay by card\n1. Open the shop\n2. Pay\nExpected: chips are credited',
      },
      { ...REQUIREMENT, label: 'Requirement', hint: 'Optional, helps to find missing cases', required: false },
    ],
    example: {
      title: 'Card purchase',
      test_cases: 'TC-1 Pay by card\n1. Open the shop\n2. Pay by card\nExpected: chips are credited\n\nTC-2 Failed payment\n1. Pay and check everything\nExpected: it works correctly',
      requirement_text: 'Players buy chip packs by card. A failed payment shows a retry message.',
    },
  },
  test_plan: {
    label: 'Test plan',
    hint: 'Scope, priorities, environments, entry and exit criteria by risk',
    fields: [
      TITLE,
      { ...REQUIREMENT, label: 'What is being released' },
      { name: 'platforms', label: 'Platforms', placeholder: 'iOS 17+, Android 13+, web' },
      { name: 'constraints', label: 'People, dates and limits', kind: 'text', placeholder: '2 QA engineers, 5 working days' },
    ],
    example: {
      title: 'Release 3.4',
      requirement_text: 'New chip shop with card payments, a redesigned lobby and a fix for the crash on start.',
      platforms: 'iOS 17+, Android 13+',
      constraints: '2 QA engineers, 5 working days, release on Friday',
    },
  },
  test_report: {
    label: 'Test report',
    hint: 'A report for stakeholders. Your numbers and defects are kept as entered',
    fields: [
      TITLE,
      { name: 'executed_scope', label: 'Tested areas', hint: 'One per line', kind: 'lines', required: true, placeholder: 'Card purchase\nLobby' },
      { name: 'not_tested_scope', label: 'Not tested', hint: 'One per line', kind: 'lines' },
      NUMBERS, DEFECTS, NOTES,
    ],
    example: {
      title: 'Release 3.4 regression',
      executed_scope: ['Card purchase', 'Lobby', 'Login'],
      not_tested_scope: ['Refunds'],
      observed_results: { passed: 118, failed: 6, blocked: 4 },
      open_defects: ['BUG-17 high: chips are credited twice after a retry', 'BUG-21 low: wrong icon in the lobby'],
    },
  },
  release_readiness: {
    label: 'Release readiness',
    hint: 'Whether to release, why, and what to fix first',
    fields: [
      TITLE,
      { name: 'release_scope', label: 'What is in the release', hint: 'One per line', kind: 'lines', required: true, placeholder: 'Card purchase\nNew lobby' },
      NUMBERS, DEFECTS, NOTES,
    ],
    example: {
      title: 'Release 3.4',
      release_scope: ['Card purchase', 'New lobby'],
      observed_results: { passed: 118, failed: 6, blocked: 4 },
      open_defects: ['BUG-17 high: chips are credited twice after a retry'],
    },
  },
};

export const taskLabel = type => TASK_TYPES[type]?.label || type;
export const taskTitle = task => task.input?.input?.title || task.input?.input?.story_title || taskLabel(task.task_type);

export const fieldTitle = name => {
  const text = name.replaceAll('_', ' ').replace(/^qa /, 'QA ').replace(/^env /, 'environment ');
  return text[0].toUpperCase() + text.slice(1);
};

export function asText(value) {
  if (value === undefined || value === null) return '';
  if (Array.isArray(value)) return value.map(asText).join('\n');
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

// Shown elsewhere on the page or not meant for people.
export const HIDDEN_RESULT_FIELDS = new Set([
  'schema_version', 'artifact_type', 'summary', 'generated_by', 'fallback', 'fallback_reason',
  'domain_id', 'used_context', 'unverified', 'test_cases', 'source_context', 'coverage', 'qa_health',
]);

export const CHOICES = {
  priority: ['low', 'medium', 'high'],
  type: ['functional', 'negative', 'boundary', 'resilience'],
  qa_priority: ['low', 'medium', 'high'],
  review_score: ['approved', 'needs_improvement', 'major_rework', 'needs_review'],
  signoff_status: ['ready', 'caution', 'not_ready', 'pending'],
  release_decision: ['ready', 'caution', 'not_ready', 'pending'],
};

export const isFinal = state => !['created', 'running'].includes(state);

/** The status that a person cares about, from the state of the task and of its result. */
export function taskStatus(task) {
  if (task.state === 'completed') {
    if (task.result?.fallback) return { label: 'No answer', kind: 'warning' };
    return task.approved_by ? { label: 'Approved', kind: 'success' } : { label: 'Draft', kind: 'info' };
  }
  return {
    created: { label: 'In the queue', kind: 'muted' },
    running: { label: 'Running', kind: 'running' },
    failed: { label: 'Failed', kind: 'danger' },
    cancelled: { label: 'Cancelled', kind: 'muted' },
  }[task.state] || { label: task.state, kind: 'muted' };
}

export function testCaseToText(testCase) {
  return [
    `${testCase.id} ${testCase.title}`,
    ...(testCase.preconditions?.length ? [`Preconditions: ${testCase.preconditions.join('; ')}`] : []),
    ...testCase.steps.map((step, index) => `${index + 1}. ${step}`),
    `Expected: ${testCase.expected_result}`,
  ].join('\n');
}

/** The follow-up that naturally uses this result as its input. */
export function nextStep(task) {
  const { result } = task;
  const input = task.input.input || {};
  if (task.state !== 'completed' || !result || result.fallback) return null;
  if (task.task_type === 'requirements_analysis') {
    return {
      type: 'test_case_generation',
      label: 'Write test cases from this',
      values: { ...input, coverage_gaps: [...result.coverage_gaps, ...result.suggested_test_areas] },
    };
  }
  if (task.task_type === 'test_case_generation') {
    return {
      type: 'manual_test_case_review',
      label: 'Review these test cases',
      values: { ...input, test_cases: result.test_cases.map(testCaseToText).join('\n\n') },
    };
  }
  if (task.task_type === 'test_report') {
    return {
      type: 'release_readiness',
      label: 'Assess release readiness',
      values: { ...input, release_scope: input.executed_scope, notes: [input.notes, result.quality_assessment].filter(Boolean) },
    };
  }
  return null;
}
