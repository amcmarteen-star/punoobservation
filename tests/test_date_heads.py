"""
The shared date-group helper (app/utils/timeutil.py).

    1  Today / Yesterday / "28 Nov" / "28 Nov 2025" (year only when it is
       not this year), in Manila time, for datetimes and plain dates
    2  the time under a header: "9:05 PM", no leading zero
    3  group_by_day keeps the newest-first order and starts a group per day

RUN

    python tests/test_date_heads.py
"""

import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.utils.timeutil import day_label, format_time, group_by_day  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  [{detail}]' if detail and not ok else ''))


def main():
    today = date(2026, 12, 1)
    check('1 today', day_label(datetime(2026, 12, 1, 8, 0), today) == 'Today')
    check('1 yesterday', day_label(datetime(2026, 11, 30, 23, 59), today) == 'Yesterday')
    check('1 this year: day and month', day_label(datetime(2026, 11, 28, 9), today) == '28 Nov',
          day_label(datetime(2026, 11, 28, 9), today))
    check('1 another year: with the year', day_label(date(2025, 11, 28), today) == '28 Nov 2025')
    # 30 Nov 17:00 UTC is 1 Dec 01:00 in Manila
    check('1 an aware time is read in Manila',
          day_label(datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc), today) == 'Today')
    check('1 no date', day_label(None, today) == 'No date')
    check('2 time only, no leading zero', format_time(datetime(2026, 12, 1, 21, 5)) == '9:05 PM')
    items = [datetime(2026, 12, 1, 9), datetime(2026, 12, 1, 8), datetime(2026, 11, 30, 7),
             datetime(2026, 11, 2, 7)]
    groups = group_by_day(items, lambda x: x, today)
    check('3 one group per day, in order',
          [g['label'] for g in groups] == ['Today', 'Yesterday', '2 Nov']
          and [len(g['items']) for g in groups] == [2, 1, 1], groups)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
