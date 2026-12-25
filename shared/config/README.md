# Shared configuration status

No shared configuration package is implemented here. Backend settings are defined in `backend/app/core/config.py` and `backend/.env.example`; browser service URLs are defined by `frontend/.env.example` and validated in `frontend/app/service-urls.ts`.

The root README summarizes both sets of variables. Do not place secrets in frontend `NEXT_PUBLIC_` settings.
