from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DESTINATION = PROJECT_ROOT / "templates" / "ccsu_input_template.xlsx"


def main() -> None:
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Student_List"
    sheet.append(["Enrollment_Number", "Marksheet_Type"])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = "A1:B2000"
    sheet.column_dimensions["A"].width = 26
    sheet.column_dimensions["B"].width = 25
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="164E63")
        cell.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 24
    for row in range(2, 2001):
        sheet.cell(row=row, column=1).number_format = "@"

    choices = '"NEP,NON-NEP,BACK,PRIVATE,PRIVATE BACK,B.Sc. (AG) Hons,B.Ed."'
    validation = DataValidation(type="list", formula1=choices, allow_blank=True)
    validation.errorTitle = "Use a CCSU dropdown option"
    validation.error = "Choose the marksheet category shown in the list."
    validation.promptTitle = "Marksheet category"
    validation.prompt = "Select one of the categories listed in the setup sheet."
    sheet.add_data_validation(validation)
    validation.add("B2:B2000")

    instructions = workbook.create_sheet("Instructions")
    instructions.append(["CCSU input workbook"])
    instructions.append(["Fill the Student_List sheet. Keep enrollment numbers as text to preserve leading zeroes."])
    instructions.append(["Required headers: Enrollment_Number and Marksheet_Type."])
    instructions.append(["Marksheet_Type must match a live portal category: B.Sc. (AG) Hons, NEP, NON-NEP, BACK, PRIVATE, PRIVATE BACK, or B.Ed."])
    instructions.append(["Degree names such as B.A. and B.COM are not dropdown options; choose the matching portal category yourself."])
    instructions.column_dimensions["A"].width = 120
    for row in instructions.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    instructions["A1"].font = Font(bold=True, size=14, color="164E63")
    workbook.save(DESTINATION)
    print(DESTINATION)


if __name__ == "__main__":
    main()
