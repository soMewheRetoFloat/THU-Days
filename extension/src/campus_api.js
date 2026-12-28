import { courseReport } from "./campus_calendar.js";
import { bookReport } from "./campus_history.js";
import { venueReport } from "./campus_sports.js";
import { cardReport } from "./dining.js";
import { libraryReport } from "./library_seats.js";

export async function queryService(service, client, account, start, end) {
  if (service === "dining") {
    return cardReport(client, start, end);
  }
  if (service === "library") {
    return libraryReport(client, start, end);
  }
  const year = Number(start.slice(0, 4));
  if (service === "courses") {
    return courseReport(client, year);
  }
  if (service === "sports") {
    return venueReport(client, year);
  }
  if (service === "books") {
    return bookReport(client, year, account);
  }
  throw new Error("没有此项学校服务。");
}
