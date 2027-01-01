# merge3

merge3(base, ours, theirs) takes three lists of lines and returns (merged_lines, had_conflict).

- A region changed on one side only takes that side's version.
- A region changed identically on both sides takes that version once, with no conflict.
- A region changed differently on both sides is a conflict and is written as:

    <<<<<<< ours
    ...our lines...
    =======
    ...their lines...
    >>>>>>> theirs

Unchanged lines stay in place. Regions separated by at least one unchanged line merge independently.
