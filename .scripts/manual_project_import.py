from django.utils import timezone
from project.constants import TaskStatusChoices
from project.models import Project
from user.models import User
from django.core.exceptions import ValidationError
from project.constants import ProjectStatusChoices
from user.models import ClientUser
from django.contrib.auth.hashers import make_password
from user.constants import UserRoleChoices
import pandas as pd

user_list = User.objects.in_bulk(field_name="email")
EXCEL_STATUS_TO_TASK_STATUS: dict[str, TaskStatusChoices] = {
    "3rd email follow up sent": TaskStatusChoices.IN_PROGRESS,
    "arrived at lfb": TaskStatusChoices.IN_PROGRESS,
    "discuss in status": TaskStatusChoices.PENDING,
    "fix problem with product": TaskStatusChoices.IN_PROGRESS,
    "gathering assets & info, intro call/meeting made": TaskStatusChoices.PENDING,
    "in clients hands": TaskStatusChoices.REVIEW,
    "in design": TaskStatusChoices.IN_PROGRESS,
    "in development": TaskStatusChoices.IN_PROGRESS,
    "in production": TaskStatusChoices.IN_PROGRESS,
    "in transit/install": TaskStatusChoices.IN_PROGRESS,
    "intro call/meeting made": TaskStatusChoices.PENDING,
    "intro call/meeting made, gathering assets & info": TaskStatusChoices.PENDING,
    "intro email sent": TaskStatusChoices.PENDING,
    "meeting w/ client": TaskStatusChoices.IN_PROGRESS,
    "need more info": TaskStatusChoices.PENDING,
    "need to start": TaskStatusChoices.PENDING,
    "needs content": TaskStatusChoices.PENDING,
    "needs edits": TaskStatusChoices.REVISIONS_REQUIRED,
    "on hold": TaskStatusChoices.PAUSED,
    "ongoing": TaskStatusChoices.IN_PROGRESS,
    "out for client approval": TaskStatusChoices.REVIEW,
    "posted": TaskStatusChoices.COMPLETED,
    "researching": TaskStatusChoices.PENDING,
    "reviewing": TaskStatusChoices.REVIEW,
    "scheduled": TaskStatusChoices.PENDING,
    "vendor quote requested": TaskStatusChoices.PENDING,
    "waiting on client": TaskStatusChoices.BLOCKED,
    "approved": TaskStatusChoices.COMPLETED,
}


clients = [
    ClientUser(
        username="blue_cove_marinas",
        email="blue_cove_marinas@clients.wearelfb.com",
        name="Blue Cove Marinas",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="boure",
        email="boure@clients.wearelfb.com",
        name="Boure",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="bpi",
        email="bpi@clients.wearelfb.com",
        name="BPI",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="caissa_k12",
        email="caissa_k12@clients.wearelfb.com",
        name="Caissa K12",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="covenant_landscape",
        email="covenant_landscape@clients.wearelfb.com",
        name="Covenant Landscape",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="dovetail",
        email="dovetail@clients.wearelfb.com",
        name="Dovetail",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="edleys",
        email="edleys@clients.wearelfb.com",
        name="Edley's",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="exlines_pizza",
        email="exlines_pizza@clients.wearelfb.com",
        name="Exlines Pizza",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="fount",
        email="fount@clients.wearelfb.com",
        name="Fount",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="go_grisanti",
        email="go_grisanti@clients.wearelfb.com",
        name="Go Grisanti",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="lfb",
        email="lfb@clients.wearelfb.com",
        name="LFB",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="looney_and_associates",
        email="looney_and_associates@clients.wearelfb.com",
        name="Looney & Associates",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="memphis_listening_lab",
        email="memphis_listening_lab@clients.wearelfb.com",
        name="Memphis Listening Lab",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="mpheart",
        email="mpheart@clients.wearelfb.com",
        name="MPHeart",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="murphy_custom_homes",
        email="murphy_custom_homes@clients.wearelfb.com",
        name="Murphy Custom Homes",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="rdc_business_development",
        email="rdc_business_development@clients.wearelfb.com",
        name="RDC Business Development",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="ready_co",
        email="ready_co@clients.wearelfb.com",
        name="Ready Co",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="shelbycounty_health_department",
        email="shelbycounty_health_department@clients.wearelfb.com",
        name="ShelbyCounty Health Department",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="stallworth",
        email="stallworth@clients.wearelfb.com",
        name="Stallworth",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="valor",
        email="valor@clients.wearelfb.com",
        name="Valor",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="wiseacre_brewing_co",
        email="wiseacre_brewing_co@clients.wearelfb.com",
        name="Wiseacre Brewing Co.",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="central_barbecue",
        email="central_barbecue@clients.wearelfb.com",
        name="Central Barbecue",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="central_station_hotel",
        email="central_station_hotel@clients.wearelfb.com",
        name="Central Station Hotel",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="hattie_bs",
        email="hattie_bs@clients.wearelfb.com",
        name="Hattie B's",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="kemmons_wilson_companies",
        email="kemmons_wilson_companies@clients.wearelfb.com",
        name="Kemmons Wilson Companies",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="mining_exchange_hotel",
        email="mining_exchange_hotel@clients.wearelfb.com",
        name="Mining Exchange Hotel",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="seoulspice",
        email="seoulspice@clients.wearelfb.com",
        name="SeoulSpice",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
    ClientUser(
        username="st_georges_school",
        email="st_georges_school@clients.wearelfb.com",
        name="St. George's School",
        password=make_password("Password123"),
        role=UserRoleChoices.CLIENT,
    ),
]

ClientUser.objects.bulk_create(clients)


def to_current_tz(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if timezone.is_naive(value):
        return timezone.make_aware(value, timezone.get_current_timezone())
    return value.astimezone(timezone.get_current_timezone())


def create_tasks(df, status_col="Stage", project=None):
    tasks = []
    df.replace({pd.NaT: None}, inplace=True)

    def find_parent_task(task_name):
        if parent_task := next(filter(lambda x: x.name == task_name, tasks), None):
            if parent_task.parent:
                return parent_task.parent
            else:
                return parent_task

    def find_blocked_by_task(task_name):
        if blocking_task := next(filter(lambda x: x.name == task_name, tasks), None):
            if blocking_task:
                return blocking_task

    for i in df.to_dict(orient="records"):
        created_at = to_current_tz(i.get("Created At"))
        updated_at = to_current_tz(i.get("Updated At"))
        completed_at = to_current_tz(i.get("Comleted At"))
        due_at = to_current_tz(i.get("Due Date"))
        description = i.get("Notes") if isinstance(i.get("Notes"), str) else ""
        status = (
            EXCEL_STATUS_TO_TASK_STATUS.get(
                i.get(status_col).lower(), TaskStatusChoices.AWAITING_APPROVAL
            )
            if i.get(status_col) and isinstance(i.get(status_col), str)
            else TaskStatusChoices.AWAITING_APPROVAL
        )
        task = Task(
            name=i.get("Name") or "Untitled",
            assignee=user_list.get(i.get("Assignee Email")),
            status=status,
            completed_at=completed_at,
            created_at=created_at,
            updated_at=updated_at,
            due_at=due_at,
            project=project,
            description=description,
        )
        if parent_task_name := i.get("Parent task"):
            task.parent = find_parent_task(parent_task_name)
        if blocked_by_task_name := i.get("Blocked By (Dependencies)"):
            blocked_by_task = find_blocked_by_task(blocked_by_task_name)
            if task.parent != blocked_by_task:
                task.depends_on = blocked_by_task
                task.dependent_status = TaskStatusChoices.COMPLETED
        tasks.append(task)

    for task in tasks:
        try:
            task.save()
        except ValidationError:
            task.name = task.name[:255]
            task.description = task.name + "\n" + task.description
            task.save()


for k, v in {
    "blue_cove_marinas@clients.wearelfb.com": ["Blue_Cove_Marinas.xlsx"],
    "boure@clients.wearelfb.com": ["Boure.xlsx"],
    "bpi@clients.wearelfb.com": ["BPI.xlsx"],
    "caissa_k12@clients.wearelfb.com": ["Caissa_K12.xlsx"],
    "covenant_landscape@clients.wearelfb.com": ["Covenant_Landscape.xlsx"],
    "dovetail@clients.wearelfb.com": ["Dovetail.xlsx"],
    "edleys@clients.wearelfb.com": ["Edley's.xlsx"],
    "exlines_pizza@clients.wearelfb.com": ["Exlines_Pizza.xlsx"],
    "fount@clients.wearelfb.com": ["Fount.xlsx"],
    "go_grisanti@clients.wearelfb.com": ["Go_Grisanti.xlsx"],
    "lfb@clients.wearelfb.com": [
        "LFB_Awards.xlsx",
        "LFB_Social_2026_.xlsx",
        "Business_Development.xlsx",
        "LFB_PM.xlsx",
        "LFB_Production_Tracking.xlsx",
    ],
    "looney_and_associates@clients.wearelfb.com": ["Looney_&_Associates.xlsx"],
    "memphis_listening_lab@clients.wearelfb.com": ["Memphis_Listening_Lab.xlsx"],
    "mpheart@clients.wearelfb.com": ["MPHeart.xlsx"],
    "murphy_custom_homes@clients.wearelfb.com": ["Murphy_Custom_Homes.xlsx"],
    "rdc_business_development@clients.wearelfb.com": ["RDC_Business_Development.xlsx"],
    "ready_co@clients.wearelfb.com": ["Ready_Co..xlsx", "Ready_Co_Social_2025_.xlsx"],
    "shelbycounty_health_department@clients.wearelfb.com": [
        "ShelbyCountyHealthDepartment.xlsx"
    ],
    "stallworth@clients.wearelfb.com": ["Stallworth.xlsx"],
    "valor@clients.wearelfb.com": ["Valor.xlsx"],
    "wiseacre_brewing_co@clients.wearelfb.com": ["Wiseacre_Brewing_Co..xlsx"],
    "central_barbecue@clients.wearelfb.com": ["Central_Barbecue.xlsx"],
    "central_station_hotel@clients.wearelfb.com": ["Central_Station_Hotel.xlsx"],
    "hattie_bs@clients.wearelfb.com": [
        "Hattie_B's.xlsx",
        "Hattie_B's_-_Marketing.xlsx",
    ],
    "kemmons_wilson_companies@clients.wearelfb.com": ["Kemmons_Wilson_Companies.xlsx"],
    "mining_exchange_hotel@clients.wearelfb.com": ["Mining_Exchange_Hotel.xlsx"],
    "seoulspice@clients.wearelfb.com": ["SeoulSpice.xlsx"],
    "st_georges_school@clients.wearelfb.com": ["St._George's_School.xlsx"],
}.items():
    for i in v:
        file_path = f".temp\\{i}"
        df = pd.read_excel(file_path, header=2)
        status_col = ""
        if "Stage" in df.columns:
            status_col = "Stage"
        elif "Status" in df.columns:
            status_col = "Status"
        project_name = i.replace(".xlsx", "").replace("_", " ")
        project, _ = Project.objects.get_or_create(
            name=project_name,
            client=ClientUser.objects.get(email=k),
            defaults={"status": ProjectStatusChoices.APPROVED_BY_OWNER},
        )
        create_tasks(df=df, status_col=status_col, project=project)
