import tempfile
import unittest
import zipfile
from pathlib import Path

from route_metrics.schedule import compare_calendar_policies


class CalendarPolicyTests(unittest.TestCase):
    def test_reversed_date_policy_changes_active_service_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "feed.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "s1,1,1,1,1,1,1,1,20261210,20191230\n",
                )
                archive.writestr(
                    "calendar_dates.txt",
                    "service_id,date,exception_type\n",
                )
                archive.writestr(
                    "trips.txt",
                    "route_id,service_id,trip_id\nr1,s1,t1\nr2,s1,t2\n",
                )
            result = compare_calendar_policies(str(path), ("2026-08-14",))
        strict, corrected = result
        self.assertEqual(strict["active_trips"], 0)
        self.assertEqual(corrected["active_trips"], 2)
        self.assertEqual(corrected["active_services"], 1)

    def test_calendar_exception_adds_service_under_both_policies(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "feed.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "calendar.txt",
                    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                    "s1,0,0,0,0,0,0,0,20260801,20191230\n",
                )
                archive.writestr(
                    "calendar_dates.txt",
                    "service_id,date,exception_type\ns1,20260813,1\n",
                )
                archive.writestr("trips.txt", "route_id,service_id,trip_id\nr1,s1,t1\n")
            result = compare_calendar_policies(str(path), ("2026-08-13",))
        self.assertEqual([row["active_trips"] for row in result], [1, 1])


if __name__ == "__main__":
    unittest.main()