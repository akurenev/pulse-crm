import type { MailAccount, MailCompose, MailFolder, MailMessage } from "../../types/mail";

const stamp = "2026-10-20T08:00:00Z";
export const demoMailAccount: MailAccount = {
  id: "demo-mail", email: "employee@example.com", display_name: "Рабочая почта", username: "employee@example.com",
  imap_host: "imap.example.com", imap_port: 993, imap_security: "ssl", smtp_host: "smtp.example.com", smtp_port: 587, smtp_security: "starttls",
  status: "active", sync_days: 30, last_synced_at: stamp, last_error: null, has_credentials: false, is_default: true, version: 1, created_at: stamp, updated_at: stamp,
};

export function demoDraft(account: MailAccount, compose: MailCompose, id: string = crypto.randomUUID()): MailMessage {
  return {
    id, account_id: account.id, folder_id: "demo-drafts", subject: compose.subject,
    from_address: account.email, from_name: account.display_name, to_addresses: compose.to_addresses,
    cc_addresses: compose.cc_addresses, bcc_addresses: compose.bcc_addresses, body_text: compose.body_text,
    body_html: null, internet_message_id: null, in_reply_to: null, references: [], thread_key: id,
    direction: "outbound", status: "draft", is_read: true, is_starred: false,
    sent_at: null, received_at: null, created_at: stamp, updated_at: stamp, version: 1,
    last_error: null, attachments: [], linked_deal_ids: [],
  };
}

const launchPlan = [
  "Коллеги, добрый день!",
  "Отправляю план запуска учебной мастерской. За неделю мы откроем запись на пробное занятие, проведём его и соберём обратную связь.",
  "До понедельника прошу каждую команду прочитать свой раздел и сообщить, кто будет на связи в день занятия.",
  "1. Понедельник. Готовим площадку",
  "Добавьте в календарь два занятия по восемь мест. Для первого занятия понадобятся коробки с синей бумагой, для второго — с жёлтой. В каждую коробку положите шаблон и три полоски для крепления.",
  "2. Вторник. Открываем запись",
  "Проверьте форму с компьютера и телефона. Запишите по одному участнику в каждую группу. Затем заполните первую группу до последнего свободного места. Убедитесь, что посетители видят дату следующего свободного занятия.",
  "3. Среда. Проверяем расписание",
  "Перенесите одну запись с четверга на пятницу. Сверьте число свободных мест с календарём. Отмените запись и убедитесь, что место снова можно забронировать.",
  "4. Четверг. Встречаем группу",
  "За полчаса до начала ведущий разложит комплекты на столах. Координатор откроет актуальный список участников и отметит приход каждого гостя.",
  "Порядок работы на занятии\n• знакомство и показ образца — 5 минут\n• подготовка деталей — 10 минут\n• сборка и оформление — 20 минут\n• выставка работ и вопросы — 10 минут",
  "5. Пятница. Обсуждаем результаты",
  "Спросите участников, как они выбрали удобное время и что можно улучшить в инструкции. На общей встрече выберем дату следующего запуска и утвердим комплект материалов.",
  "Спасибо за помощь! Жду подтверждения от каждой команды до конца дня.\nПроектная команда",
].join("\n\n");

interface DemoLetter {
  sender: string;
  mailbox: string;
  subject: string;
  text: string;
  minutesAgo: number;
  cc?: string[];
  unread?: boolean;
  starred?: boolean;
  proposal?: boolean;
}

const inbox: DemoLetter[] = [
  {
    sender: "Тестовый клиент", mailbox: "client", minutesAgo: 0, unread: true, starred: true, proposal: true,
    subject: "Согласование предложения",
    text: "Добрый день!\n\nСпасибо за предложение. Подскажите, пожалуйста, возможную дату поставки и условия оплаты.\n\nВо вложении наш вариант спецификации. Проверьте, пожалуйста, количество комплектов во второй строке.\n\nС уважением,\nТестовый клиент",
  },
  {
    sender: "Тестовый партнёр", mailbox: "partner", minutesAgo: 25, cc: ["colleague@example.com"],
    subject: "Встреча по проекту",
    text: "Коллеги, добрый день!\n\nПредлагаю обсудить детали проекта завтра в 11:00. Будет ли удобно?\n\nЭто демонстрационное письмо.",
  },
  {
    sender: "Проектная команда", mailbox: "demo-project", minutesAgo: 48, unread: true,
    subject: "План запуска проекта",
    text: launchPlan,
  },
  {
    sender: "Учебный склад", mailbox: "demo-stock", minutesAgo: 75,
    subject: "Материалы для мастерской",
    text: "Подготовили бумагу и шаблоны для обеих групп.\n\nКоробки можно забрать после обеда. Запасные комплекты упаковали отдельно.",
  },
  {
    sender: "Студия макетов", mailbox: "demo-design", minutesAgo: 113, starred: true,
    subject: "Новый вариант обложки",
    text: "Увеличили заголовок и добавили рисунок месяца.\n\nПосмотрите, пожалуйста, как выглядит обложка на телефоне. Помещается ли название мастерской в две строки?",
  },
  {
    sender: "Отдел закупок", mailbox: "demo-supply", minutesAgo: 1185, unread: true,
    subject: "Образцы цветной бумаги",
    text: "Получили образцы трёх оттенков. Для пробного занятия предлагаем взять голубой и жёлтый.\n\nНужно ли заказать ещё белую бумагу для шаблонов?",
  },
  {
    sender: "Демо Типография", mailbox: "demo-print", minutesAgo: 1240,
    subject: "Пробный тираж готов",
    text: "Добрый день!\n\nНапечатали по одному экземпляру каждого буклета. Проверьте, пожалуйста, порядок страниц и поля для заметок.",
  },
  {
    sender: "Группа поддержки", mailbox: "demo-support", minutesAgo: 1360,
    subject: "Вопросы участников",
    text: "Собрали частые вопросы о записи на занятия. Чаще всего спрашивают, можно ли перенести бронь.\n\nПредлагаем добавить в подтверждение короткую инструкцию.",
  },
  {
    sender: "Учебная площадка", mailbox: "demo-venue", minutesAgo: 1450, unread: true,
    subject: "Зал для второй группы",
    text: "На пятницу свободен малый зал. В нём восемь рабочих мест и отдельный стол для ведущего.\n\nПодойдёт ли такая расстановка?",
  },
  {
    sender: "Тестовый поставщик", mailbox: "demo-vendor", minutesAgo: 2570, starred: true,
    subject: "Сроки доставки наборов",
    text: "Подтверждаем доставку учебных наборов в среду до полудня.\n\nЕсли удобнее принять коробки во вторник вечером, сообщите об этом сегодня.",
  },
  {
    sender: "Редакция мастерской", mailbox: "demo-editor", minutesAgo: 2760,
    subject: "Правки к инструкции",
    text: "Разделили третий шаг на два и добавили схему сгиба.\n\nПожалуйста, соберите один образец по новой инструкции и отметьте непонятные места.",
  },
  {
    sender: "Учебный центр", mailbox: "demo-training", minutesAgo: 2890,
    subject: "Расписание открытых занятий",
    text: "На следующей неделе планируем два занятия по работе с бумагой.\n\nПодскажите, какую тему лучше предложить начинающим участникам?",
  },
  {
    sender: "Команда выставки", mailbox: "demo-exhibit", minutesAgo: 4130, unread: true,
    subject: "Подписи к экспонатам",
    text: "Для выставки работ подготовили карточки с названием мастерской и описанием техники.\n\nКакой высоты сделать подставки под карточки?",
  },
  {
    sender: "Служба доставки", mailbox: "demo-delivery", minutesAgo: 4370,
    subject: "Упаковка для образцов",
    text: "Добрый день!\n\nДля объёмных моделей предлагаем широкие коробки с бумажными вставками. Сколько моделей планируете отправить на выставку?",
  },
  {
    sender: "Группа испытателей", mailbox: "demo-review", minutesAgo: 5670,
    subject: "Итоги пробного занятия",
    text: "Все участники успели закончить работу за отведённое время. Больше всего вопросов вызвал последний этап сборки.\n\nК следующей встрече подготовим наглядный пример.",
  },
];

export const demoMailMessages: MailMessage[] = inbox.map((letter, index) => {
  const id = `demo-incoming-${index + 1}`;
  const date = new Date(Date.parse(stamp) - letter.minutesAgo * 60_000).toISOString();
  return {
    ...demoDraft(demoMailAccount, {
      subject: letter.subject, body_text: letter.text, to_addresses: [demoMailAccount.email],
      cc_addresses: letter.cc ?? [], bcc_addresses: [],
    }, id),
    folder_id: "demo-inbox", direction: "inbound", status: "received",
    from_address: `${letter.mailbox}@example.com`, from_name: letter.sender,
    is_read: !letter.unread, is_starred: letter.starred ?? false,
    received_at: date, created_at: date, updated_at: date,
    attachments: letter.proposal ? [{
      id: "demo-proposal", message_id: id, original_filename: "Предложение.pdf",
      content_type: "application/pdf", size_bytes: 245760, sha256: "",
    }] : [],
  };
});

export const demoMailFolders: MailFolder[] = [
  ["inbox", "Входящие"], ["sent", "Отправленные"], ["drafts", "Черновики"], ["archive", "Архив"], ["trash", "Корзина"],
].map(([kind, display_name]) => ({
  id: `demo-${kind}`, account_id: demoMailAccount.id, name: kind, display_name, kind: kind as MailFolder["kind"],
  unread_count: kind === "inbox" ? inbox.filter((letter) => letter.unread).length : 0,
  total_count: kind === "inbox" ? inbox.length : 0,
}));
