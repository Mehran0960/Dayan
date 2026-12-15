# یافته‌های اکتشاف API دایان

تاریخ بررسی: 2026-12-15

## منابع بررسی‌شده

- صفحه ورود پنل همکار: https://dayanaffiliate.com/panel/login
- فایل JavaScript عمومی پنل: https://dayanaffiliate.com/assets/index.b47970bb.js
- کانال توزیع محتوای تبلیغاتی و ویدئویی: https://t.me/Dayan_video
- کانال معرفی محصولات: https://t.me/dayanaff_pr

## ورود همکار

کد عمومی پنل این درخواست را اجرا می‌کند:

```
POST https://apipro.dayano.com/api/admin/v1/partner-accounts/signin
JSON body: {"username": "...", "password": "..."}
```

کد پنل مقدار `response.data.data` را به‌عنوان token دریافت و مستقیماً در هدر Bearer استفاده می‌کند. قرارداد در کد عمومی frontend دیده شده، اما هنوز با حساب واقعی smoke test نشده است.

## API همکار

Base URL:

```
https://NewApi.DayanAffiliate.com/api/partner/v1/
```

درخواست‌های GET مشاهده‌شده در کد frontend:

| مسیر | هدف قابل تشخیص |
|---|---|
| `accounts/me` | اطلاعات حساب همکار |
| `shops` | فروشگاه‌های متصل |
| `advertises/configs` | تنظیمات و فیلترهای تبلیغات |
| `products?title=...&shopDomain=...` | جست‌وجوی محصولات |
| `banners?advertiseArea=...&advertiseKind=...&shopDomain=...&productIds=...` | دریافت بنرها |

این درخواست‌ها از هدر `Authorization: Bearer <token>` استفاده می‌کنند. کد کلاینت در این مخزن فقط متدهای GET دارد.

## مواردی که هنوز نیازمند تأییدند

- ساختار واقعی پاسخ ورود و اعتبار token در حساب حاضر
- schema دقیق فهرست فروشگاه‌ها و تنظیمات تبلیغ
- schema جست‌وجوی محصولات، بنرها و فیلترهای صفحه‌بندی
- روش رسمی و مجاز دریافت کمیسیون و وضعیت سفارش‌های تأییدشده/مرجوعی
- محدودیت نرخ درخواست و سیاست نسخه‌بندی API

تا زمان تأیید، endpointها را قرارداد پایدار یا API رسمی مستندشده تلقی نمی‌کنیم. خطاها و پاسخ‌های خام ذخیره یا چاپ نمی‌شوند.
