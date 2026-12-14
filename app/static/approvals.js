/* Which pending approvals the chat page shows, and how each card reads.

   Pure data, no DOM: the page renders whatever this returns, and the tests
   exercise the same code. An item this does not describe is left out of the
   chat card rather than shown with guessed fields, because a card that
   misrepresents what will happen on approve is worse than no card. */
(function (root) {
  'use strict';

  function show(value) {
    return value === undefined || value === null || value === '' ? '(none)' : String(value);
  }

  function describeApproval(item) {
    if (!item || typeof item !== 'object') return null;
    var payload = item.payload || {};
    var expires = 'Expires ' + String(item.expires_at || '');

    if (item.provider === 'google_calendar' && item.action === 'create') {
      return {
        kind: 'calendar',
        head: 'Calendar event waiting for you. Nothing is created until you approve this exact event. ' + expires,
        rows: [
          ['Title', show(payload.title)],
          ['Start', show(payload.start)],
          ['End', show(payload.end)],
          ['Location', show(payload.location)],
          ['Description', show(payload.description)],
          ['Calendar', 'primary']
        ],
        approveLabel: 'Approve and create',
        rejectLabel: 'Reject',
        approvedMessage: 'Approved. The event was created in Google Calendar.',
        rejectedMessage: 'Rejected. Nothing was created.'
      };
    }

    if (item.provider === 'gmail' && item.action === 'send') {
      return {
        kind: 'email',
        head: 'Email waiting for you. Nothing is sent until you approve this exact message. ' + expires,
        rows: [
          ['To', show(payload.to)],
          ['Subject', show(payload.subject)],
          ['Body', show(payload.body)]
        ],
        approveLabel: 'Approve and send',
        rejectLabel: 'Reject',
        approvedMessage: 'Approved. The email was sent from Gmail.',
        rejectedMessage: 'Rejected. Nothing was sent.'
      };
    }

    return null;
  }

  function supported(item) {
    return describeApproval(item) !== null;
  }

  root.AETHERApprovals = { describeApproval: describeApproval, supported: supported };
})(typeof window !== 'undefined' ? window : globalThis);
