from datetime import date, timedelta


def post_init_hook(env):
    """Publish the demo week so the warehouse and TV boards aren't empty
    right after install - they only ever show a snapshot frozen by Publish."""
    monday = date.today() - timedelta(days=date.today().weekday())
    friday = monday + timedelta(days=4)
    snapshot = env['brekupa.board.snapshot']._get_or_create_for_company(env.company)
    snapshot.action_publish(monday.isoformat(), friday.isoformat())
