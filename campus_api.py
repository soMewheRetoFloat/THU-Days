from campus_calendar import course_report
from campus_history import book_report
from campus_sports import venue_report
from card_transport import card_report
from library_seats import library_report


async def query(service, client, account, start, end):
    if service == "dining":
        return await card_report(client, start, end)
    if service == "library":
        return await library_report(client, start, end)
    year = int(start[:4])
    if service == "courses":
        return await course_report(client, year)
    if service == "sports":
        return await venue_report(client, year)
    if service == "books":
        return await book_report(client, year, account)
    raise ValueError("没有此项学校服务。")
