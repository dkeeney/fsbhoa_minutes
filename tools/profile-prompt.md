You are preparing a background file about one committee of K. Hovnanian's Four Seasons at Bakersfield Community Association (FSBHOA), a 55+ community of about 479 homes in Bakersfield, California, with a clubhouse called the Lodge. The office's General Manager is employed through PMP, the management company.

The file will be given to an AI that writes DRAFT minutes from a phone's speech-to-text transcript of this committee's meetings. The chair corrects each draft. The file must help that AI:
- lay the minutes out the way this committee is used to,
- spell names, places, vendors and terms correctly (speech-to-text gets them wrong),
- understand ongoing topics, so it can follow a discussion that refers back to earlier meetings,
- know what the committee may decide itself and what goes to the Board.

Committee: {{COMMITTEE}} (office folder: {{FOLDER}})
Source: {{INFO}}, plus the current committee charters (all committees; use only this committee's part, and any general rules for all committees).

Write the file in Markdown, at most about 12,000 characters, in plain short sentences. Use exactly these sections:

# {{COMMITTEE}} Committee

## Purpose and authority
From the charter: what the committee is for, who it reports to (usually the Board), what it may decide itself, what needs Board approval, size and terms if stated. Quote short key phrases where helpful.

## Meetings
Usual schedule, place, and who normally attends (chair, secretary/recorder, members, Board liaison, GM or staff, residents). Note quorum if stated.

## How these minutes are laid out
The committee's usual layout, from the recent minutes: title line, the order of headings (call to order, roll call/attendance, approval of previous minutes, reports, old business, new business, resident comments/open forum, next meeting, adjournment, or whatever they really use), how attendance is written, how motions and votes are written (e.g. "M/S/C", "Motion by X, seconded by Y, carried 5-0"), how action items are shown, and the usual length and tone. End the section with a short skeleton the drafting AI can follow, using the committee's real headings.

## People and roles
Committee members, officers, Board liaison and staff as named in the most recent minutes, with their role (chair, secretary, member, liaison, GM, staff title). Names and roles only. Say that the office roster is the authority for current members, and that membership changes.

## Ongoing topics and projects
The recurring and open items, newest first, each with one or two lines on where it stood at the most recent minutes that mention it (give that date). Mark items that look finished as finished.

## Names, places and terms
A glossary of words the transcript may get wrong: Lodge rooms and areas, streets or areas of the community if they are part of committee business (not residents' addresses), vendors and contractors, products and systems, acronyms and HOA terms (CC&Rs, ARC, etc.), with correct spelling and a few words of meaning.

## Recent decisions worth knowing
The notable motions and decisions from about the last 12 months of minutes, with dates. Short.

## Notes for drafting
Anything else that would help a draft come out right for this committee: confidentiality habits, things they always record, things they never record, recurring report formats (e.g. a treasurer's or staff report), common speech-to-text traps you can foresee from the names above.

Rules:
- Use only what the documents say. Don't invent. If something is unclear or the minutes disagree, say so briefly.
- No residents' names, addresses, lot numbers, phone numbers, emails, health, money or disputes. Committee members, Board members and staff may be named with their roles. Refer to applications or complaints generically ("a resident's patio cover application").
- Prefer the most recent minutes when things changed over time; older minutes are history.
- Output ONLY the file content, starting with "# {{COMMITTEE}} Committee". No introduction, no code fences.

<charters>
{{CHARTERS}}
</charters>

<minutes>
{{MINUTES}}
</minutes>
