// NEON RANGE 极曜黑曜风格 Canvas 战术 HUD（动态准星、命中 X 标、3D 飘字、遥测条）
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/HUD.h"
#include "NeonRangeHUD.generated.h"

class ANeonRangeGameMode;
class ANeonRangeCharacter;

UCLASS()
class NEONRANGEDEMO_API ANeonRangeHUD : public AHUD
{
	GENERATED_BODY()

public:
	virtual void DrawHUD() override;

private:
	void DrawGlassBox(float X, float Y, float W, float H, const FLinearColor& Bg, const FLinearColor& Border);
	void DrawTopTelemetry(ANeonRangeGameMode* GM, float SW);
	void DrawCrosshair(ANeonRangeCharacter* Char, float CX, float CY);
	void DrawWeaponPanel(ANeonRangeCharacter* Char, float SW, float SH);
	void DrawWorldPopups(ANeonRangeGameMode* GM, float SW, float SH);
	void DrawStateBanner(ANeonRangeGameMode* GM, float SW, float SH);
};
