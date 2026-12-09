// NEON RANGE 极曜黑曜风格 Canvas 战术 HUD 实现
#include "NeonRangeHUD.h"
#include "NeonRangeCharacter.h"
#include "NeonRangeGameMode.h"
#include "Engine/Canvas.h"
#include "Engine/Engine.h"
#include "Engine/World.h"

void ANeonRangeHUD::DrawHUD()
{
	Super::DrawHUD();
	if (!Canvas || !GEngine) return;

	const float SW = Canvas->ClipX;
	const float SH = Canvas->ClipY;
	const float CX = SW * 0.5f;
	const float CY = SH * 0.5f;

	ANeonRangeGameMode* GM = GetWorld() ? GetWorld()->GetAuthGameMode<ANeonRangeGameMode>() : nullptr;
	ANeonRangeCharacter* Char = Cast<ANeonRangeCharacter>(GetOwningPawn());

	if (GM)
	{
		DrawWorldPopups(GM, SW, SH);
		DrawTopTelemetry(GM, SW);
	}
	if (Char)
	{
		DrawCrosshair(Char, CX, CY);
		DrawWeaponPanel(Char, SW, SH);
	}
	if (GM)
	{
		DrawStateBanner(GM, SW, SH);
	}

	// 左下角键位提示条
	const float HintW = 490.0f;
	const float HintH = 34.0f;
	DrawGlassBox(24.0f, SH - HintH - 22.0f, HintW, HintH,
		FLinearColor(0.02f, 0.04f, 0.08f, 0.72f),
		FLinearColor(0.22f, 0.74f, 0.97f, 0.28f));
	DrawText(
		TEXT("WASD MOVE   |   LMB FIRE   |   RMB ADS   |   1/2 WEAPON   |   R RELOAD   |   F RESTART"),
		FLinearColor(0.66f, 0.76f, 0.88f, 0.95f),
		38.0f, SH - HintH - 13.0f,
		GEngine->GetSmallFont(), 1.0f, false);
}

void ANeonRangeHUD::DrawGlassBox(float X, float Y, float W, float H, const FLinearColor& Bg, const FLinearColor& Border)
{
	DrawRect(Bg, X, Y, W, H);
	DrawLine(X, Y, X + W, Y, Border, 1.5f);
	DrawLine(X, Y + H, X + W, Y + H, Border, 1.0f);
	DrawLine(X, Y, X, Y + H, Border, 1.0f);
	DrawLine(X + W, Y, X + W, Y + H, Border, 1.0f);
}

void ANeonRangeHUD::DrawTopTelemetry(ANeonRangeGameMode* GM, float SW)
{
	const float BarW = FMath::Min(760.0f, SW - 48.0f);
	const float BarH = 66.0f;
	const float X0 = (SW - BarW) * 0.5f;
	const float Y0 = 18.0f;

	const bool bLowTime = (GM->GetMatchState() == ENeonGameState::Playing) && (GM->GetTimeRemaining() <= 10.0f);
	const FLinearColor BorderCol = bLowTime
		? FLinearColor(0.96f, 0.25f, 0.37f, 0.85f)
		: FLinearColor(0.22f, 0.74f, 0.97f, 0.45f);

	DrawGlassBox(X0, Y0, BarW, BarH, FLinearColor(0.02f, 0.035f, 0.075f, 0.80f), BorderCol);

	// 顶部青绿渐变强调线
	DrawRect(FLinearColor(0.22f, 0.74f, 0.97f, 0.85f), X0, Y0, BarW * 0.5f, 2.5f);
	DrawRect(FLinearColor(0.06f, 0.73f, 0.51f, 0.85f), X0 + BarW * 0.5f, Y0, BarW * 0.5f, 2.5f);

	UFont* SmallF = GEngine->GetSmallFont();
	UFont* LargeF = GEngine->GetLargeFont();

	const float ColW = BarW / 5.0f;
	auto DrawStat = [&](int32 Idx, const FString& Label, const FString& Value, const FLinearColor& ValCol)
	{
		const float CX = X0 + ColW * Idx + ColW * 0.5f;
		float LW = 0, LH = 0, VW = 0, VH = 0;
		GetTextSize(Label, LW, LH, SmallF, 0.92f);
		GetTextSize(Value, VW, VH, LargeF, 1.25f);
		DrawText(Label, FLinearColor(0.55f, 0.67f, 0.82f, 0.9f), CX - LW * 0.5f, Y0 + 9.0f, SmallF, 0.92f, false);
		DrawText(Value, ValCol, CX - VW * 0.5f, Y0 + 26.0f, LargeF, 1.25f, false);
	};

	DrawStat(0, TEXT("SCORE"), FString::Printf(TEXT("%05d"), GM->GetScore()), FLinearColor(0.94f, 0.97f, 1.0f, 1.0f));
	DrawStat(1, TEXT("COMBO"), FString::Printf(TEXT("x%d (%d)"), GM->GetMultiplier(), GM->GetCombo()),
		GM->GetMultiplier() >= 4 ? FLinearColor(1.0f, 0.86f, 0.22f, 1.0f) : FLinearColor(0.22f, 0.80f, 1.0f, 1.0f));
	DrawStat(2, TEXT("TIME"), FString::Printf(TEXT("%.1fs"), GM->GetTimeRemaining()),
		bLowTime ? FLinearColor(1.0f, 0.28f, 0.38f, 1.0f) : FLinearColor(0.22f, 0.92f, 0.65f, 1.0f));
	DrawStat(3, TEXT("WAVE"), FString::Printf(TEXT("W-%d"), GM->GetWave()), FLinearColor(0.75f, 0.55f, 1.0f, 1.0f));
	DrawStat(4, TEXT("ACCURACY"), FString::Printf(TEXT("%.0f%%"), GM->GetAccuracyPercent()), FLinearColor(0.86f, 0.92f, 0.98f, 1.0f));

	// 连击衰减光条
	const float ComboRatio = GM->GetComboMeterRatio();
	if (ComboRatio > 0.0f)
	{
		DrawRect(FLinearColor(0.08f, 0.14f, 0.24f, 0.9f), X0 + 2.0f, Y0 + BarH - 4.0f, BarW - 4.0f, 3.0f);
		DrawRect(FLinearColor(0.22f, 0.82f, 1.0f, 0.95f), X0 + 2.0f, Y0 + BarH - 4.0f, (BarW - 4.0f) * ComboRatio, 3.0f);
	}
}

void ANeonRangeHUD::DrawCrosshair(ANeonRangeCharacter* Char, float CX, float CY)
{
	const FLinearColor Accent = Char->GetWeaponAccentColor();
	const float Gap = (Char->IsADS() ? 4.0f : 7.5f) + Char->GetCrosshairBloom();
	const float Len = Char->IsADS() ? 10.0f : 12.0f;
	const float Thick = 2.0f;

	// 中心点
	DrawRect(FLinearColor::White, CX - 1.5f, CY - 1.5f, 3.0f, 3.0f);
	// 四向动态战术准星
	DrawLine(CX - Gap - Len, CY, CX - Gap, CY, Accent, Thick);
	DrawLine(CX + Gap, CY, CX + Gap + Len, CY, Accent, Thick);
	DrawLine(CX, CY - Gap - Len, CX, CY - Gap, Accent, Thick);
	DrawLine(CX, CY + Gap, CX, CY + Gap + Len, Accent, Thick);

	// 命中 X 标闪光
	const float HAlpha = Char->GetHitmarkerAlpha();
	if (HAlpha > 0.01f)
	{
		FLinearColor HC = Char->GetHitmarkerColor();
		HC.A = HAlpha;
		const float HS = Char->WasLastHitCrit() ? 15.0f : 11.0f;
		const float HG = 4.5f;
		const float HT = Char->WasLastHitCrit() ? 2.8f : 2.0f;
		DrawLine(CX - HS, CY - HS, CX - HG, CY - HG, HC, HT);
		DrawLine(CX + HG, CY - HG, CX + HS, CY - HS, HC, HT);
		DrawLine(CX - HS, CY + HS, CX - HG, CY + HG, HC, HT);
		DrawLine(CX + HG, CY + HG, CX + HS, CY + HS, HC, HT);
	}
}

void ANeonRangeHUD::DrawWeaponPanel(ANeonRangeCharacter* Char, float SW, float SH)
{
	const float W = 256.0f;
	const float H = 76.0f;
	const float X = SW - W - 24.0f;
	const float Y = SH - H - 22.0f;
	const FLinearColor Accent = Char->GetWeaponAccentColor();

	DrawGlassBox(X, Y, W, H, FLinearColor(0.02f, 0.035f, 0.075f, 0.82f), Accent * 0.65f);
	DrawRect(Accent, X, Y, 4.0f, H);

	const FString WName = (Char->GetWeaponMode() == ENeonWeaponMode::Railgun)
		? TEXT("[2] RAILGUN  ·  3 DMG")
		: TEXT("[1] PULSE RIFLE  ·  AUTO");
	DrawText(WName, Accent, X + 16.0f, Y + 10.0f, GEngine->GetSmallFont(), 1.0f, false);

	const FString AmmoStr = Char->IsReloading()
		? TEXT("RELOADING...")
		: FString::Printf(TEXT("%02d / %02d"), Char->GetCurrentAmmo(), Char->GetMaxAmmo());
	DrawText(AmmoStr, FLinearColor(0.95f, 0.98f, 1.0f, 1.0f), X + 16.0f, Y + 29.0f, GEngine->GetLargeFont(), 1.35f, false);

	// 弹药/换弹进度条
	const float BarX = X + 16.0f;
	const float BarY = Y + H - 14.0f;
	const float BarW = W - 32.0f;
	const float Ratio = Char->IsReloading()
		? Char->GetReloadProgress()
		: (static_cast<float>(Char->GetCurrentAmmo()) / static_cast<float>(FMath::Max(1, Char->GetMaxAmmo())));
	DrawRect(FLinearColor(0.09f, 0.14f, 0.24f, 0.95f), BarX, BarY, BarW, 5.0f);
	DrawRect(Char->IsReloading() ? FLinearColor(1.0f, 0.72f, 0.15f, 1.0f) : Accent, BarX, BarY, BarW * Ratio, 5.0f);
}

void ANeonRangeHUD::DrawWorldPopups(ANeonRangeGameMode* GM, float SW, float SH)
{
	UFont* MedF = GEngine->GetMediumFont();
	for (const FNeonScorePopup& P : GM->GetPopups())
	{
		const FVector Scr = Project(P.WorldPos);
		if (Scr.Z <= 0.0f || Scr.X < 0.0f || Scr.X > SW || Scr.Y < 0.0f || Scr.Y > SH)
		{
			continue;
		}
		const float Alpha = FMath::Clamp(1.0f - (P.Age / P.Duration), 0.0f, 1.0f);
		FLinearColor Col = P.Color;
		Col.A = Alpha;
		float TW = 0, TH = 0;
		GetTextSize(P.Text, TW, TH, MedF, 1.15f);
		DrawText(P.Text, FLinearColor(0.0f, 0.0f, 0.0f, Alpha * 0.7f), Scr.X - TW * 0.5f + 1.5f, Scr.Y - TH * 0.5f + 1.5f, MedF, 1.15f, false);
		DrawText(P.Text, Col, Scr.X - TW * 0.5f, Scr.Y - TH * 0.5f, MedF, 1.15f, false);
	}
}

void ANeonRangeHUD::DrawStateBanner(ANeonRangeGameMode* GM, float SW, float SH)
{
	UFont* LargeF = GEngine->GetLargeFont();
	UFont* MedF = GEngine->GetMediumFont();
	UFont* SmallF = GEngine->GetSmallFont();

	if (GM->GetMatchState() == ENeonGameState::Ready)
	{
		const float W = 500.0f;
		const float H = 74.0f;
		const float X = (SW - W) * 0.5f;
		const float Y = 102.0f;
		DrawGlassBox(X, Y, W, H, FLinearColor(0.02f, 0.04f, 0.09f, 0.74f), FLinearColor(0.22f, 0.74f, 0.97f, 0.55f));
		const FString Title = TEXT("NEON RANGE  ·  BUILT BY UE5 AGENT HARNESS");
		const FString Sub = TEXT("AIM & LEFT-CLICK ANY TARGET TO START 60s CHALLENGE");
		float TW = 0, TH = 0, SW2 = 0, SH2 = 0;
		GetTextSize(Title, TW, TH, MedF, 1.08f);
		GetTextSize(Sub, SW2, SH2, SmallF, 1.0f);
		DrawText(Title, FLinearColor(0.28f, 0.84f, 1.0f, 1.0f), (SW - TW) * 0.5f, Y + 14.0f, MedF, 1.08f, false);
		DrawText(Sub, FLinearColor(0.88f, 0.94f, 1.0f, 0.95f), (SW - SW2) * 0.5f, Y + 42.0f, SmallF, 1.0f, false);
	}
	else if (GM->GetMatchState() == ENeonGameState::GameOver)
	{
		const float W = 460.0f;
		const float H = 244.0f;
		const float X = (SW - W) * 0.5f;
		const float Y = (SH - H) * 0.5f - 20.0f;
		DrawGlassBox(X, Y, W, H, FLinearColor(0.02f, 0.035f, 0.08f, 0.90f), FLinearColor(0.06f, 0.78f, 0.55f, 0.82f));
		DrawRect(FLinearColor(0.06f, 0.78f, 0.55f, 0.95f), X, Y, W, 4.0f);

		auto CenterTxt = [&](const FString& Txt, float OffY, UFont* Fnt, float Scale, const FLinearColor& Col)
		{
			float TW = 0, TH = 0;
			GetTextSize(Txt, TW, TH, Fnt, Scale);
			DrawText(Txt, Col, (SW - TW) * 0.5f, Y + OffY, Fnt, Scale, false);
		};

		CenterTxt(TEXT("MISSION COMPLETE"), 22.0f, LargeF, 1.45f, FLinearColor(0.25f, 0.95f, 0.68f, 1.0f));
		CenterTxt(FString::Printf(TEXT("RANK  %s"), *GM->GetRankLetter()), 64.0f, LargeF, 1.85f, FLinearColor(1.0f, 0.86f, 0.22f, 1.0f));
		CenterTxt(FString::Printf(TEXT("SCORE: %d    |    BEST: %d"), GM->GetScore(), GM->GetHighScore()), 118.0f, MedF, 1.15f, FLinearColor::White);
		CenterTxt(FString::Printf(TEXT("KILLS: %d   |   BULLSEYE: %d   |   MAX COMBO: %d"),
			GM->GetTargetsDestroyed(), GM->GetBullseyeCount(), GM->GetMaxCombo()), 150.0f, SmallF, 1.02f, FLinearColor(0.72f, 0.82f, 0.94f, 1.0f));
		CenterTxt(FString::Printf(TEXT("ACCURACY: %.1f%% (%d / %d)"),
			GM->GetAccuracyPercent(), GM->GetShotsHit(), GM->GetShotsFired()), 176.0f, SmallF, 1.02f, FLinearColor(0.55f, 0.84f, 1.0f, 1.0f));
		CenterTxt(TEXT("LEFT-CLICK  OR  PRESS [F] / [R]  TO PLAY AGAIN"), 208.0f, SmallF, 1.05f, FLinearColor(0.35f, 1.0f, 0.72f, 1.0f));
	}
}
