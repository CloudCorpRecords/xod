#include "TreeBridgeLibrary.h"

#include "Engine/Blueprint.h"
#include "EdGraphSchema_K2.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "UObject/UnrealType.h"
#include "Components/ActorComponent.h"
#include "Components/SceneComponent.h"
#include "Engine/SCS_Node.h"
#include "Engine/SimpleConstructionScript.h"
#include "GameFramework/Actor.h"
#include "Engine/World.h"
#include "Editor.h"

FString UTreeBridgeLibrary::GetVariableType(UBlueprint* Blueprint, FName VarName)
{
	if (!Blueprint || !Blueprint->GeneratedClass)
	{
		return FString();
	}
	FProperty* Prop = Blueprint->GeneratedClass->FindPropertyByName(VarName);
	if (!Prop)
	{
		return FString();
	}
	return Prop->GetClass()->GetName();
}

void UTreeBridgeLibrary::AddVariableToBlueprint(UBlueprint* Blueprint, FName VarName, const FString& VarType, bool& bOutOk, FString& OutReport)
{
	bOutOk = false;
	if (!Blueprint)
	{
		OutReport = TEXT("FAIL: null Blueprint");
		return;
	}

	FEdGraphPinType PinType;
	FString ExpectedPropClass;
	if (VarType.Equals(TEXT("int"), ESearchCase::IgnoreCase))
	{
		PinType.PinCategory = UEdGraphSchema_K2::PC_Int;
		ExpectedPropClass = TEXT("IntProperty");
	}
	else if (VarType.Equals(TEXT("float"), ESearchCase::IgnoreCase))
	{
		PinType.PinCategory = UEdGraphSchema_K2::PC_Real;
		// UE 5.9: the float subcategory is PC_Float (PC_Real + NAME_None trips a
		// checkf in KismetCompilerMisc CreatePropertyForVariable -- proven by crash,
		// TreeWorld pass 9, 2026-12-13. See the pre-compile guard below.)
		PinType.PinSubCategory = UEdGraphSchema_K2::PC_Float;
		ExpectedPropClass = TEXT("FloatProperty");
	}
	else if (VarType.Equals(TEXT("bool"), ESearchCase::IgnoreCase))
	{
		PinType.PinCategory = UEdGraphSchema_K2::PC_Boolean;
		ExpectedPropClass = TEXT("BoolProperty");
	}
	else if (VarType.Equals(TEXT("string"), ESearchCase::IgnoreCase))
	{
		PinType.PinCategory = UEdGraphSchema_K2::PC_String;
		ExpectedPropClass = TEXT("StrProperty");
	}
	else
	{
		OutReport = FString::Printf(TEXT("FAIL: unsupported VarType '%s'"), *VarType);
		return;
	}

	// Pre-compile guard (the "safe verb" contract): never hand the Kismet
	// compiler a malformed pin type -- for PC_Real it checkf-crashes the editor
	// instead of returning an error. Validate here and fail cleanly.
	if (PinType.PinCategory == UEdGraphSchema_K2::PC_Real &&
		PinType.PinSubCategory != UEdGraphSchema_K2::PC_Float &&
		PinType.PinSubCategory != UEdGraphSchema_K2::PC_Double)
	{
		OutReport = TEXT("FAIL: malformed PC_Real pin (subcategory must be PC_Float or PC_Double); compile refused");
		return;
	}

	if (!FBlueprintEditorUtils::AddMemberVariable(Blueprint, VarName, PinType))
	{
		OutReport = FString::Printf(TEXT("FAIL: AddMemberVariable returned false for '%s'"), *VarName.ToString());
		return;
	}

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
	FKismetEditorUtilities::CompileBlueprint(Blueprint);

	const FString ReadBack = GetVariableType(Blueprint, VarName);
	const bool bVerified = ReadBack.Equals(ExpectedPropClass, ESearchCase::IgnoreCase);
	OutReport = FString::Printf(TEXT("var=%s requested=%s readback=%s expected=%s verified=%s bp_status=%d"),
		*VarName.ToString(), *VarType, *ReadBack, *ExpectedPropClass,
		bVerified ? TEXT("true") : TEXT("false"), (int32)Blueprint->Status);
	bOutOk = bVerified;
}

void UTreeBridgeLibrary::AddComponentToBlueprint(UBlueprint* Blueprint, const FString& ComponentClassPath, FName ComponentName, FName ParentComponentName, bool& bOutOk, bool& bOutConstructsInSpawn, FString& OutReport)
{
	bOutOk = false;
	bOutConstructsInSpawn = false;

	if (!Blueprint)
	{
		OutReport = TEXT("FAIL: null Blueprint");
		return;
	}
	if (ComponentName.IsNone())
	{
		OutReport = TEXT("FAIL: ComponentName is None");
		return;
	}

	UClass* CompClass = LoadClass<UActorComponent>(nullptr, *ComponentClassPath);
	if (!CompClass)
	{
		OutReport = FString::Printf(TEXT("FAIL: could not load component class '%s'"), *ComponentClassPath);
		return;
	}

	USimpleConstructionScript* SCS = Blueprint->SimpleConstructionScript;
	if (!SCS)
	{
		OutReport = TEXT("FAIL: Blueprint has no SimpleConstructionScript");
		return;
	}

	// Duplicate-name guard: a second node with the same variable name is the
	// exact shuffle that cost the pass-11 hero its gun template. Refuse.
	for (USCS_Node* Node : SCS->GetAllNodes())
	{
		if (Node && Node->GetVariableName() == ComponentName)
		{
			OutReport = FString::Printf(TEXT("FAIL: component '%s' already exists in this Blueprint"), *ComponentName.ToString());
			return;
		}
	}

	// Resolve the parent node (NAME_None / "RootComponent" = SCS root).
	USCS_Node* ParentNode = nullptr;
	const bool bWantRoot = ParentComponentName.IsNone() || ParentComponentName == FName(TEXT("RootComponent"));
	if (!bWantRoot)
	{
		for (USCS_Node* Node : SCS->GetAllNodes())
		{
			if (Node && Node->GetVariableName() == ParentComponentName)
			{
				ParentNode = Node;
				break;
			}
		}
		if (!ParentNode)
		{
			OutReport = FString::Printf(TEXT("FAIL: parent component '%s' not found in SCS"), *ParentComponentName.ToString());
			return;
		}
		if (!CompClass->IsChildOf(USceneComponent::StaticClass()))
		{
			OutReport = TEXT("FAIL: attaching under a parent component requires a SceneComponent subclass");
			return;
		}
	}

	USCS_Node* NewNode = SCS->CreateNode(CompClass, ComponentName);
	if (!NewNode)
	{
		OutReport = TEXT("FAIL: SCS CreateNode returned null");
		return;
	}
	if (ParentNode)
	{
		ParentNode->AddChildNode(NewNode);
	}
	else
	{
		SCS->AddNode(NewNode);
	}

	FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
	FKismetEditorUtilities::CompileBlueprint(Blueprint);

	// Verify (a): node present in the SCS after compile, with the expected class.
	bool bNodeVerified = false;
	for (USCS_Node* Node : SCS->GetAllNodes())
	{
		if (Node && Node->GetVariableName() == ComponentName && Node->ComponentClass == CompClass)
		{
			bNodeVerified = true;
			break;
		}
	}
	if (!bNodeVerified)
	{
		OutReport = FString::Printf(TEXT("FAIL: node '%s' not found in SCS after compile"), *ComponentName.ToString());
		return;
	}

	// Verify (b): the construct test -- spawn the compiled class in the editor
	// world and census the instance's components. An add that "succeeds" but
	// does not construct is the silent failure this verb exists to kill.
	if (Blueprint->GeneratedClass && Blueprint->GeneratedClass->IsChildOf(AActor::StaticClass()) && GEditor)
	{
		UWorld* World = GEditor->GetEditorWorldContext().World();
		if (World)
		{
			FActorSpawnParameters SpawnParams;
			SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
			AActor* TestActor = World->SpawnActor<AActor>(Blueprint->GeneratedClass, FVector(0.0, 0.0, -100000.0), FRotator::ZeroRotator, SpawnParams);
			if (TestActor)
			{
				for (UActorComponent* Comp : TestActor->GetComponents())
				{
					if (Comp && Comp->GetFName() == ComponentName && Comp->GetClass() == CompClass)
					{
						bOutConstructsInSpawn = true;
						break;
					}
				}
				TestActor->Destroy();
			}
		}
	}

	OutReport = FString::Printf(TEXT("component=%s class=%s node_verified=true constructs_in_spawn=%s bp_status=%d"),
		*ComponentName.ToString(), *CompClass->GetName(),
		bOutConstructsInSpawn ? TEXT("true") : TEXT("false"), (int32)Blueprint->Status);
	bOutOk = bNodeVerified && bOutConstructsInSpawn;
}
