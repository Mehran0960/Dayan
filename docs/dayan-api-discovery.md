# یافته‌های اکتشاف API دایان

آخرین بررسی زنده: ۱۵ دسامبر ۲۰۲۶

## منابع بررسی‌شده

- صفحه ورود پنل همکار: https://dayanaffiliate.com/panel/login
- فایل JavaScript عمومی پنل: https://dayanaffiliate.com/assets/index.b47970bb.js
- کانال محتوای تبلیغاتی: https://t.me/Dayan_video

## ورود همکار

کد عمومی پنل این درخواست را اجرا می‌کند:

```
POST https://apipro.dayano.com/api/admin/v1/partner-accounts/signin
JSON body: {"username": "...", "password": "..."}
```

کد پنل مقدار `response.data.data` را به‌عنوان token دریافت و مستقیماً در هدر Bearer استفاده می‌کند. اجرای واقعی smoke test با Secrets حساب موفق شد.

## API همکار

Base URL:

```
https://NewApi.DayanAffiliate.com/api/partner/v1/
```

درخواست‌های GET مشاهده‌شده و با حساب واقعی آزمایش‌شده:

| مسیر | هدف | وضعیت |
|---|---|---|
| `accounts/me` | اطلاعات حساب همکار | موفق |
| `shops` | فروشگاه‌های متصل | موفق |
| `advertises/configs` | تنظیمات و فیلترهای تبلیغ | موفق |
| `products?title=...&shopDomain=...` | جست‌وجوی محصولات | موفق |
| `banners?advertiseArea=...&advertiseKind=...&shopDomain=...&productIds=...` | دریافت بنرها | موفق |

نمونه اجرای واقعی: ۳۳ فروشگاه، ۳ مجموعه تنظیمات، ۵۰ نتیجه محصول از یک فروشگاه نمونه و ۵ بنر. این تعدادها مقدار ثابت یا تضمین‌شده نیستند.

## فیلدهای محصول مشاهده‌شده

`id`, `title`, `brandTitle`, `categoryTitle`, `priceToman`, `discountPriceToman`, `discountPercent`, `discountExpirationDate`, `minCount`, `maxCount`, `urlTitle`, `fullUrlTitle`.

در نمونه واقعی بررسی‌شده فیلد کمیسیون در شیء محصول دیده نشد. قیمت یا تخفیف را نباید به‌عنوان پورسانت تفسیر کرد.

## فیلدهای بنر مشاهده‌شده

`title`, `caption`, `price`, `productId`, `imageUrls`, `fastCartShortUrlAddress`.

URLهای کوتاه و تصاویر ممکن است مقادیر حساس یا موقت داشته باشند؛ در log یا snapshot عمومی ذخیره نمی‌شوند.

## مواردی که هنوز نیازمند تأییدند

- endpoint رسمی گزارش سفارش، وضعیت وصول/مرجوعی و کیف پول
- روش معتبر دریافت کمیسیون قطعی هر کالا یا کمپین
- schema و صفحه‌بندی دقیق محصولات
- محدودیت نرخ درخواست و سیاست نسخه‌بندی API

تا زمان تأیید، هیچ endpoint یا فیلد حدس زده‌شده‌ای برای محاسبه سود واقعی استفاده نمی‌شود.
