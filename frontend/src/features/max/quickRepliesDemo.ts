import { ApiError } from "../../lib/api";
import type { ReplyLibrary, ReplyTemplate } from "./QuickReplies";

let library: ReplyLibrary = {
  version: 0, can_manage: true,
  items: [
    { title: "Приветствие", body: "Здравствуйте! Чем могу помочь?" },
    { title: "Номер заказа", body: "Подскажите, пожалуйста, номер заказа. Проверю его статус." },
    { title: "Заявка принята", body: "Заявку приняли в работу. О результатах напишем здесь." },
    { title: "Уточнить ошибку", body: "Пришлите, пожалуйста, текст ошибки или снимок экрана без личных данных." },
  ],
};

export function demoReplies() {
  return library;
}

export function saveDemoReplies(version: number, items: ReplyTemplate[]) {
  if (version !== library.version) throw new ApiError("Быстрые ответы изменились", 409);
  library = { ...library, items, version: version + 1 };
  return library;
}
