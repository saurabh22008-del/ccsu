from pathlib import Path

from openpyxl import Workbook


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DESTINATION = PROJECT_ROOT / "templates" / "demo_input_do_not_fetch.xlsx"


def main() -> None:
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Student_List"
    sheet.append(["Enrollment_Number", "Marksheet_Type"])
    sheet.append(["DEMO-0001", "NEP"])
    sheet.append(["DEMO-0002", "B.A."])
    sheet.append(["DEMO-0001", "PRIVATE"])
    for row in range(2, 5):
        sheet.cell(row=row, column=1).number_format = "@"
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 24
    sheet.column_dimensions["B"].width = 24
    info = workbook.create_sheet("Read_Me")
    info.append(["DEMO ONLY — synthetic enrollment values; never submit this file to the CCSU portal."])
    info.column_dimensions["A"].width = 100
    workbook.save(DESTINATION)
    print(DESTINATION)


if __name__ == "__main__":
    main()
